# Estratégia de Persistência e Sincronização

A seguir detalhamos a arquitetura de persistência, comunicação de rede e segurança (idempotência) de eventos do projeto `gate_automation-microController`. As definições abaixo refletem a **implementação real em código (MicroPython)** deste microcontrolador, diferindo de abstrações comuns baseadas em bancos de dados relacionais e endpoints dedicados de sincronização em lote.

## 1. Esquema de Persistência Local (Cache e Outbox)

Ao invés de utilizar uma tabela SQLite, a persistência local (por limitações de hardware e simplicidade do sistema de arquivos) é realizada através de **arquivos JSON gerenciados pela classe `StorageManager`**. Os arquivos são gravados de forma segura e atômica utilizando arquivos temporários (`.tmp`) e renomeação no nível do SO (`os.rename`), o que impede a corrupção do arquivo caso haja queda de energia no exato milissegundo da escrita.

A persistência é dividida em dois arquivos:

*   **`history.json` (Cache Downstream de Autorizações):** Guarda o histórico das tags lidas e sua última situação de autorização. Funciona como um mecanismo de contingência para quando o servidor principal ficar indisponível (offline). A estrutura armazenada na lista contém os seguintes campos principais em dicionários:
    *   `tag_code`: String com a identificação/hexadecimal da tag (substitui a ideia de `tag_id`).
    *   `authorized`: Booleano indicando se a tag tem permissão (substitui lógicas baseadas em `permissao_valida_ate`).
    *   `updated_at`: Timestamp local registrando a última vez em que essa tag foi vista e confirmada pelo servidor principal.
    *   *Regra de Armazenamento:* Há um limite padrão (`max_history_size` = 100). Ocorrendo excedente, a lista utiliza lógica FIFO, descartando os registros mais antigos.

*   **`outbox.json` (Fila Upstream de Eventos):** Armazena as passagens que ocorreram enquanto o microcontrolador estava offline e precisam ser repassadas para o sistema principal.
    *   `id`: Um pseudo-UUID (ex: `{timestamp}_{tag_code}`).
    *   `tag_code`: Código da tag lida.
    *   `source`: Fonte da leitura (ex: "RFID_OFFLINE").
    *   `timestamp`: Horário em que ocorreu a leitura.
    *   `attempts`: Contador de tentativas de sincronização (re-tentativas).
    *   *Regra de Armazenamento:* Limitado por `max_outbox_size` (padrão 200). Se a fila lotar durante um apagão de rede longo, as novas passagens não descartam as antigas (para não perder o histórico inicial), mas o sistema passa a contabilizar um medidor de perdas (`overflow_count`).

## 2. Descrição da API REST (Integração com o Servidor)

O microcontrolador **não** implementa rotas segregadas do tipo `/sync/pull-permissions` ou `/sync/push-logs`. Todo o tráfego em direção ao sistema principal de acesso e registros ocorre convergido **em um único endpoint** da API REST do servidor.

*   **Endpoint Principal (Configurável, Padrão: `POST /api/raspberry/access`):**
    *   **Fluxo de "Pull" (Consulta Contínua/Online):** O microcontrolador não faz um *download* em massa das permissões de acesso da rede. Sempre que uma tag é lida, ele realiza uma requisição POST online enviando o `{ "tag_code": "..." }`. Se a API principal devolver que o acesso é permitido (`{ "open": true }` ou `{ "decision": "allowed" }`), o portão abre, e essa tag é imediatamente guardada/atualizada no `history.json` como cache. Em resumo, a atualização da base downstream ocorre gradualmente sob demanda.
    *   **Fluxo de "Push" (Sincronização Offline Outbox):** A função `sync_outbox_item()` acionada pelo loop principal usa este **mesmo endpoint** para descarregar o `outbox.json`. A diferença é que a requisição POST é enriquecida com metadados para alertar o servidor que não se trata de uma abertura em tempo real, mas sim do repasse de um evento ocorrido no passado. Os dados extras enviados são: `{ "offline_pass": true, "offline_timestamp": <timestamp_original> }` (e, se houve lotação da fila, relata o `outbox_overflow_count`).

## 3. Tratamento de Idempotência e Desduplicação (UUID/Hash)

Para evitar que o Sistema Integrado de Gestão (SIG) processe o mesmo evento diversas vezes ou armazene leituras excessivas (lixo físico), o controle de unicidade/idempotência é realizado em duas frentes:

1.  **Desduplicação Física Imediata (Deduplicação de RFID):** Como o leitor de proximidade dispara dezenas de frames por segundo enquanto o cartão/tag está encostado, a classe `TagReader` utiliza uma janela temporal configurável (`rfid_dedup_seconds`, padrão 2s). Dentro desse período, o mesmo `tag_code` lido não é sequer processado pela rede ou pela outbox, garantindo que "permanecer com o cartão encostado no sensor" gere uma e apenas uma transação.
2.  **Identificação Única Offline (Pseudo-UUID no Outbox):** Diferente de um sistema com UUIDv4 complexo, cada item do outbox offline recebe um ID composto via composição de string: `f"{now}_{tag_code}"` (sendo `now` o timestamp da passagem). Isto garante a chave primária que amarra o controle das tentativas locais na fila.
3.  **Relógio Físico Baseado em API (Sincronização de Data):** A coerência dos UUIDs e dos `timestamps` depende fortemente do relógio interno. Para evitar que os timestamps comecem do zero a cada vez que o hardware perde energia (pois o Pico W não possui bateria de relógio persistente/RTC), a classe `Relogio` no código intercepta o *header* HTTP `Date` da comunicação contínua com a API `/api/raspberry/access`. Isso calibra o _epoch time_ local (offset da inicialização), estabilizando a geração dos timestamps que servem como pilar da assinatura do evento (hashes e IDs). Quando o servidor recebe o parâmetro `offline_timestamp`, essa estabilidade evita registros colidentes com datas incoerentes.

