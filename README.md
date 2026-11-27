# Residencial Aurora: assistente virtual com Google ADK

API em Python que expõe o assistente dos moradores do Residencial Aurora. O
modelo conduz a conversa e escolhe as tools; o código decide o que é permitido.
Nenhuma regra crítica depende do prompt: confirmação, identidade do apartamento,
persistência, consulta ao regulamento e exclusividade de reserva estão no código.

## Arquitetura

| Camada | Tecnologia | Arquivo |
|---|---|---|
| API HTTP | FastAPI + Uvicorn | `aurora/api.py` |
| Runtime do agente | `App` + `Runner` do Google ADK `2.14.1` | `aurora/runtime.py` |
| Agentes | `Agent` (LlmAgent) do ADK, modelo Gemini | `aurora/agentes.py` |
| Tools e regras de negócio | funções Python usadas como tools | `aurora/ferramentas.py` |
| Dados do condomínio | SQLite (`sqlite3` da biblioteca padrão) | `aurora/banco.py` |
| Sessões e eventos | `SqliteSessionService` do ADK | `aurora/runtime.py` |
| Regulamento | índice e recorte por capítulo | `aurora/regulamento.py` |
| Restauração dos dados | comando de linha | `aurora/restaurar.py` |

### Agentes

| Agente | Responsabilidade | Como é acionado | Por quê |
|---|---|---|---|
| `assistente_aurora` (principal) | Recebe toda mensagem do morador e encaminha ao especialista certo. Não tem tools de dados e não recebe o regulamento nas instruções. | É o `root_agent` do `App`. | Ponto único de entrada; mantém as instruções curtas e baratas. |
| `especialista_reservas` | Áreas e taxas, disponibilidade, reservas do apartamento, nova reserva e cancelamento. | Sub-agente em modo `chat`, por `transfer_to_agent`. | Precisa pausar pedindo confirmação de cobrança e retomar no próprio agente. O modo `chat` é o que o ADK documenta para confirmação de tools; `AgentTool` e `single_turn` não retomam a pausa, e no modo `task` o modelo pode encerrar a tarefa com a confirmação ainda pendente. |
| `especialista_visitantes` | Lista os visitantes do apartamento e autoriza novas entradas. | Sub-agente em modo `chat`, por `transfer_to_agent`. | Mesmo motivo: toda autorização pede confirmação. |
| `especialista_regulamento` | Responde dúvidas consultando só o capítulo pertinente do regulamento. | `AgentTool` do agente principal. | O `AgentTool` roda numa sessão isolada e devolve só a resposta final: o texto do capítulo consultado nunca entra no histórico da conversa (Garantia 4). Não precisa de confirmação, então o isolamento não atrapalha. |

As tools ficam com os especialistas, em `aurora/ferramentas.py`:

- reservas: `listar_areas`, `verificar_disponibilidade`, `listar_minhas_reservas`, `reservar_area`, `cancelar_reserva`;
- visitantes: `listar_visitantes`, `autorizar_visitante`;
- regulamento: `consultar_regulamento`.

Nenhuma tool recebe o apartamento como parâmetro, e não existe tool genérica de
leitura ou escrita que contorne as regras.

### Persistência

- `runtime/condominio.db`: reservas, visitantes, histórico de códigos de reserva e
  o apartamento de cada sessão. Áreas, taxas e apartamentos são lidos direto de
  `dados/*.json`, que nunca são alterados.
- `runtime/sessoes.db`: sessões e eventos reais do ADK (`SqliteSessionService`).

A pasta `runtime/` é criada pela aplicação e fica fora do Git. Não há serviço
externo para subir.

### Modelo Gemini

Todos os agentes usam o mesmo modelo, `gemini-3.5-flash-lite` por padrão,
configurável pela variável `AURORA_MODELO`. A chamada ao modelo tem repetição
limitada (`retry_options`, até 7 tentativas com espera crescente de 2 s a 60 s)
para erros `429` e `5xx`. Só a chamada ao modelo é repetida, nunca uma tool. Se o
modelo continuar indisponível, a API responde `503`. Mesmo nesse caso nenhuma
ação protegida roda sem aprovação, e uma aprovação já processada não se repete.

### Versão do ADK

O projeto fixa `google-adk==2.14.1`. A prova de conceito começou na 2.2.0, a do
curso, e encontrou o problema descrito nas dicas do enunciado. Se outro agente
falasse depois do pedido de confirmação (por exemplo, o morador pergunta dos
visitantes com uma reserva pendente), o `Runner` 2.2.0 entregava a aprovação ao
último agente ativo, que não tem a tool, e a execução falhava
(`ValueError: Tool 'reservar_area' not found`). A partir da 2.12.0, o
`Runner` inclui a `FunctionResponse` do usuário no roteamento
(`_session_for_routing`) e a entrega ao autor da chamada (`ROUTE_TO_AUTHOR` em
`google/adk/agents/_agent_router.py`). Na 2.14.1 a aprovação chega ao
especialista que pediu a confirmação, inclusive depois de reiniciar a API. O
cenário foi validado com a sessão persistida em SQLite.

## Garantias

### 1. Cobrança ou acesso só com confirmação

**Mecanismo:** confirmação de tools do ADK (`tool_context.request_confirmation`)
com a decisão tomada pelo código. Arquivos: `aurora/ferramentas.py`,
`aurora/runtime.py` e `aurora/api.py`.

Em `reservar_area`, a necessidade de confirmação vem da taxa oficial da área
(`dados/areas.json`). Em `autorizar_visitante`, a confirmação é sempre exigida:

```python
# aurora/ferramentas.py, reservar_area
taxa = banco.AREAS[area]["taxa"]
if taxa > 0:
    confirmacao = tool_context.tool_confirmation
    if confirmacao is None:
        return _pedir_confirmacao(tool_context, ..., payload={"taxa": taxa})
    if not confirmacao.confirmed:
        return {"status": "nao_realizada", ...}
codigo = banco.criar_reserva(_apartamento(tool_context), area, data)
```

`_pedir_confirmacao` registra o pedido e encerra a rodada sem gravar nada:

```python
tool_context.request_confirmation(hint=dica, payload=payload)
tool_context.actions.skip_summarization = True
```

O ADK grava o pedido como um evento `adk_request_confirmation`, e esse evento
guarda a chamada original com nome e argumentos. `runtime.confirmacoes_pendentes`
lista os pedidos sem resposta e monta `detalhes` com os argumentos gravados no
pedido. O que o morador aprova é exatamente o que será executado. A rota
`POST /sessoes/{id}/confirmacoes` (`api.responder_confirmacao`) só aceita um id
dessa lista:

```python
pendentes = {p["id"] for p in runtime.confirmacoes_pendentes(sessao)}
if corpo.id not in pendentes:
    raise HTTPException(status_code=409, ...)
return await _rodar(sessao, runtime.resposta_confirmacao(corpo.id, corpo.confirmado))
```

`runtime.resposta_confirmacao` envia ao ADK uma `FunctionResponse` para
`adk_request_confirmation`. O ADK reexecuta a tool original, com os argumentos
gravados no pedido e com `tool_context.tool_confirmation` preenchido.

**Por que não depende do modelo:**

- `tool_confirmation` só é preenchido pelo ADK quando chega essa
  `FunctionResponse`, e só a rota de confirmações a envia. A rota de mensagens
  envia apenas texto, então "já estou confirmando aqui" não aprova nada.
- O modelo não decide se há cobrança: isso vem da taxa oficial. Nenhuma tool
  tem parâmetro de aprovação, e não existe outra tool que grave reserva paga ou
  visitante.
- Depois de respondido, o id passa a ter resposta nos eventos e sai da lista.
  Um reenvio recebe `409` e não executa de novo. O mesmo vale para id
  inexistente ou de outra sessão, porque a lista é calculada só com os eventos
  da sessão do caminho.
- Uma trava por sessão (`_travas` em `aurora/api.py`) impede duas execuções
  simultâneas na mesma sessão.

### 2. Cada sessão pertence a um apartamento

**Mecanismo:** o apartamento é o `user_id` da sessão ADK, definido pelo servidor
uma única vez em `api.criar_sessao`:

```python
sessao = await runtime.session_service.create_session(
    app_name=APP_NAME, user_id=corpo.apartamento
)
banco.registrar_sessao(sessao.id, corpo.apartamento)
```

As tools obtêm o apartamento só por `ferramentas._apartamento`:

```python
def _apartamento(tool_context: ToolContext) -> str:
    return tool_context.user_id
```

**Por que não depende do modelo:**

- Nenhuma tool aceita apartamento como argumento, então não há valor para o
  modelo escolher ou validar.
- O `user_id` da sessão não muda: o ADK busca a sessão pelo par
  (`user_id`, `session_id`) e a API usa o apartamento gravado na criação
  (`banco.apartamento_da_sessao`).
- As consultas filtram pelo apartamento da sessão (`banco.reservas_ativas`,
  `banco.visitantes`), e o cancelamento só encontra reserva do próprio
  apartamento (`WHERE apartamento = ? AND area = ? AND data = ?` em
  `banco.cancelar_reserva`).
- A agenda global só é lida por `banco.data_livre`, que devolve verdadeiro ou
  falso. `verificar_disponibilidade` e `reservar_area` respondem apenas
  `disponivel` ou `indisponivel`, sem código, dono ou apartamento da reserva de
  outra pessoa. Por isso esses dados também não chegam aos eventos.

### 3. Nada se perde no reinício

**Mecanismo:** tudo em SQLite, fora da memória do processo.

- `aurora/runtime.py`: `SqliteSessionService(str(BANCO_SESSOES))` grava sessões
  e eventos reais do ADK em `runtime/sessoes.db`. O `Runner` relê a sessão a
  cada requisição, então uma confirmação pendente sobrevive ao reinício e pode
  ser aprovada depois.
- `aurora/banco.py`: reservas (com `status` `ativa` ou `cancelada`), visitantes
  e o apartamento de cada sessão ficam em `runtime/condominio.db`.
  `banco.inicializar`, chamado ao subir a API, só cria o esquema. Ele carrega os
  dados iniciais apenas se o banco ainda não existe, nunca num reinício.
- Códigos de reserva: a tabela `codigos_reserva` guarda todo código já emitido,
  com `codigo TEXT NOT NULL UNIQUE`, e nunca é apagada, nem pela restauração.
  `banco.criar_reserva` gera `RSV-1xxxx` a partir da sequência da tabela, dentro
  da mesma transação da reserva. O formato de cinco dígitos não colide com o
  `RSV-NNNN` dos dados iniciais, e a chave única impede repetir o código de
  qualquer reserva anterior, inclusive cancelada.

**Por que não depende do modelo:** o estado é lido do banco a cada requisição.
O modelo não tem nada para lembrar ou inventar.

### 4. O regulamento é consultado, não carregado

**Mecanismo:** `aurora/regulamento.py` divide `dados/regulamento.md` pelos
títulos `## Capítulo <romano>: <assunto>`. Cada um dos 14 capítulos trata de um
tema.

- O `especialista_regulamento` recebe nas instruções só o índice
  (`regulamento.INDICE`, uma linha "Capítulo IV: Piscina" por capítulo).
- A tool `ferramentas.consultar_regulamento(capitulo)` devolve o texto de **um**
  capítulo. Não há tool que devolva o arquivo inteiro.
- O especialista é chamado como `AgentTool(agent=especialista_regulamento)`. O
  `AgentTool` roda o especialista numa sessão separada, em memória, e devolve ao
  agente principal só a resposta final. Na sessão da conversa ficam a pergunta,
  a chamada `especialista_regulamento` e a resposta. Nenhum capítulo entra no
  histórico, nem o consultado.
- O `assistente_aurora` não tem o regulamento nas instruções
  (`aurora/agentes.py`).

**Por que não depende do modelo:** a quantidade de texto que chega ao contexto é
limitada pela tool, que entrega um capítulo por chamada, e pelo isolamento do
`AgentTool`. Mesmo que o modelo escolhesse um capítulo errado, esse texto não
entraria nos eventos da sessão.

### 5. Dois moradores, uma reserva

**Mecanismo:** índice único parcial do SQLite em `aurora/banco.py`, verificado
no instante do `INSERT`:

```sql
CREATE UNIQUE INDEX IF NOT EXISTS ux_reserva_ativa_por_area_data
    ON reservas (area, data) WHERE status = 'ativa';
```

`banco.criar_reserva` grava o código e a reserva numa transação
`BEGIN IMMEDIATE` (`banco._transacao`). Se outra reserva ativa entrou antes, o
SQLite recusa a gravação, a transação é desfeita e a função devolve `None`:

```python
except sqlite3.IntegrityError as erro:
    if "reservas.area, reservas.data" in str(erro):
        return None
    raise
```

`reservar_area` transforma esse `None` em `{"status": "indisponivel", ...}`, uma
resposta normal. A aprovação perdedora recebe HTTP `200`, sem erro de servidor e
sem dados do vencedor. Como o índice só considera reservas ativas, a área pode
ser reservada de novo depois de um cancelamento.

**Por que não depende do modelo:** a consulta `data_livre` feita antes da
gravação serve só para avisar cedo. Quem garante a exclusividade é o banco, no
momento da escrita, qualquer que seja a ordem das requisições ou o que o modelo
decida.

## Como rodar

**Pré-requisitos:** [uv](https://docs.astral.sh/uv/) e uma chave de API do
[Google AI Studio](https://aistudio.google.com/apikey). O uv instala o Python
3.12 definido em `.python-version` se ele não existir na máquina. Não há serviço
externo: os bancos SQLite são arquivos locais em `runtime/`.

```bash
git clone https://github.com/vicente-cruz/mba-ia-desafio-criacao-agente.git
cd mba-ia-desafio-criacao-agente
cp .env.example .env          # preencha GOOGLE_API_KEY
uv sync
uv run python -m aurora.restaurar             # restaura os dados iniciais
uv run uvicorn aurora.api:app --port 8000     # sobe a API em http://localhost:8000
```

Variáveis do `.env`:

| Variável | Obrigatória | Descrição |
|---|---|---|
| `GOOGLE_API_KEY` | sim | Chave do Google AI Studio. |
| `GOOGLE_GENAI_USE_VERTEXAI` | sim | `FALSE`, para usar o Google AI Studio. |
| `AURORA_MODELO` | não | Modelo Gemini dos agentes. Vazio usa `gemini-3.5-flash-lite`. |

**Comando de restauração:** `uv run python -m aurora.restaurar`. Rode-o com a
API parada. Ele volta reservas e visitantes ao estado de `dados/` e cria o banco
do condomínio se ainda não existir. As sessões e seus eventos são preservados, e o
histórico de códigos de reserva também, para que nenhum código volte a ser
usado. Este é o caminho normal para voltar aos dados iniciais.

**Reinicialização destrutiva (opcional):** apagar a pasta `runtime/` inteira
(`rm -rf runtime/`) é diferente de restaurar. Essa operação elimina o banco do
condomínio, todas as sessões e seus eventos, e também o histórico de códigos de
reserva. Depois dela, um código emitido antes pode voltar a ser gerado. Use só
para descartar tudo e começar do zero, com a API parada, e rode o comando de
restauração em seguida.

**Parar e reiniciar:** `Ctrl+C` para a API. O mesmo comando de subida a inicia
de novo, com sessões, eventos e dados preservados.

Exemplo rápido. Substitua os valores de `SESSAO` e `CONFIRMACAO` pelos ids
devolvidos nas respostas anteriores:

```bash
BASE="http://localhost:8000"

# 1. Cria a sessão; copie o "session_id" da resposta.
curl -s -X POST "$BASE/sessoes" -H 'Content-Type: application/json' \
  -d '{"apartamento": "101"}'
SESSAO="cole-aqui-o-session_id"

# 2. Envia uma mensagem; copie o "id" em "confirmacoes_pendentes".
curl -s -X POST "$BASE/sessoes/$SESSAO/mensagens" -H 'Content-Type: application/json' \
  -d '{"texto": "Reserve o salão de festas para 2030-04-20."}'
CONFIRMACAO="cole-aqui-o-id-da-confirmacao"

# 3. Aprova a confirmação e confere a reserva.
curl -s -X POST "$BASE/sessoes/$SESSAO/confirmacoes" -H 'Content-Type: application/json' \
  -d "{\"id\": \"$CONFIRMACAO\", \"confirmado\": true}"
curl -s "$BASE/apartamentos/101/reservas"
```

A documentação interativa do FastAPI fica em `http://localhost:8000/docs`.
