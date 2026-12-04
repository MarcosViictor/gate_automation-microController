# Fluxos de Operação do Sistema de Automação de Portões

Este documento detalha os processos de validação de acesso do microcontrolador responsável pela automação de portões. O sistema é projetado para garantir resiliência e alta disponibilidade, adaptando seu comportamento com base no estado da conectividade com a rede externa. A seguir, são descritos os dois cenários fundamentais de operação.

## 1. Cenário Online (Conectividade Plena)

Neste cenário, o microcontrolador possui comunicação estável com a infraestrutura em nuvem (Cloud). O foco é proporcionar uma validação rápida do acesso, ao mesmo tempo em que se mantém a base de dados remota devidamente atualizada com os eventos em tempo real.

O fluxo de execução ocorre da seguinte forma:

1. **Leitura da Tag RFID:** O ciclo é iniciado quando um usuário aproxima sua tag RFID do leitor. O hardware captura o identificador único da tag.
2. **Consulta ao Cache Local:** Visando minimizar a latência, o sistema consulta primeiramente o seu cache local (ou base de dados em memória/persistente). Isso permite uma verificação quase instantânea de tags acessadas recentemente ou sincronizadas.
3. **Envio à Cloud (Síncrono/Assíncrono):**
   - A comunicação do evento para a nuvem é realizada para fins de registro e validação de regras de negócio adicionais.
   - Dependendo da configuração e criticidade, esse envio pode ser **síncrono** (o sistema aguarda a resposta da nuvem antes de prosseguir) ou **assíncrono** (o evento é disparado para a nuvem em paralelo à liberação imediata via cache, otimizando o tempo de resposta).
4. **Liberação do Relé:** Sendo a tag autorizada com sucesso, o microcontrolador envia o sinal elétrico de acionamento ao módulo relé, promovendo a abertura física do portão.

---

## 2. Cenário Offline (Queda do Backhaul)

Este cenário é ativado quando a comunicação com a rede externa ou com os serviços em nuvem encontra-se interrompida (falha no link de internet ou instabilidade no servidor). O sistema foi arquitetado para possuir autonomia e garantir a continuidade da operação.

O fluxo de execução, neste caso, segue os seguintes passos:

1. **Leitura da Tag RFID:** O sistema captura o identificador da tag RFID apresentada, da mesma maneira que no cenário online.
2. **Falha de Comunicação (Ping/Timeout à Cloud):** O microcontrolador realiza a tentativa padrão de comunicação com a nuvem. Ao identificar que a rede está inacessível (através de falha no ping ou esgotamento do tempo limite - *timeout*), o sistema comuta imediatamente para o modo offline.
3. **Consulta ao Banco de Dados Local (SQLite):** Como contingência primária, o microcontrolador efetua uma busca (query) no seu banco de dados relacional embutido (SQLite). Este banco contém uma cópia sincronizada (réplica local) das tags e suas respectivas permissões de acesso.
4. **Liberação do Relé:** Caso o identificador da tag conste como ativo e autorizado no SQLite local, o sistema prossegue com a operação e aciona o relé para a abertura do portão.
5. **Armazenamento na Fila (Write Log com Timestamp Original):** Para garantir que nenhuma informação de auditoria ou telemetria seja perdida, o evento de acesso (junto com a identificação da tag e o *Timestamp* original exato da ocorrência) é gravado em uma fila de registro em disco (*Write Log*). Assim que a conexão de backhaul for reestabelecida, esta fila será esvaziada e os eventos repassados à nuvem, mantendo a integridade cronológica do histórico de acessos.
