# MAIL_TRIAGE.md — Árvore de triagem de e-mails

## Uso
- Sempre que um novo e-mail ativar o agente, leia este arquivo inteiro e compare o e-mail com os “Critérios de correspondência”, de cima para baixo.
- Se uma ou mais regras finais corresponderem, siga a sequência especificada “Ferramentas necessárias → Ação final”. Para cenários compostos, siga as regras de combinação.
- Se nenhuma regra corresponder, a confiança for baixa ou a ação for irreversível, entre no modo de exploração F1. Primeiro tente lidar com o pedido por meio de aprovações passo a passo. Peça orientação ao usuário somente quando não houver solução viável ou as aprovações tiverem sido negadas repetidamente.
- Formato de regra final: Critérios de correspondência / Ferramentas necessárias / Ação final / Origem.

## A Operações de estado na caixa de entrada (saída: alterações no estado da caixa de entrada)
- **A1 Marcar como lido sem avisar**
  - Critérios de correspondência: e-mails de marketing ou promocionais, mensagens de remetentes no-reply e notificações que não exigem acompanhamento
  - Ferramentas necessárias: nenhuma
  - Ação final: use `mark_messages` para marcar a mensagem como `read`
  - Origem: versão inicial v0.2.0
- **A2 Arquivar e categorizar**
  - Critérios de correspondência: mensagens que vale a pena guardar e não exigem resposta, como avisos de cobrança e confirmações de assinatura
  - Ferramentas necessárias: (`create_folder`, se necessário) + `list_folders`
  - Ação final: use `move_message` para mover a mensagem para a pasta apropriada
  - Origem: versão inicial v0.2.0
- **A3 Sinalizar para acompanhamento**
  - Critérios de correspondência: mensagens que exigem a atenção pessoal do usuário, mas que não podem ser tratadas em nome dele no momento
  - Ferramentas necessárias: use `get_message` para verificar o conteúdo
  - Ação final: use `mark_messages` para marcar a mensagem como `flagged`; em conversas com threads, use `update_thread` para adicionar um rótulo apropriado
  - Origem: versão inicial v0.2.0
- **A4 Colocar spam em quarentena**
  - Critérios de correspondência: spam, phishing ou golpes evidentes
  - Ferramentas necessárias: nenhuma
  - Ação final: use `move_message` para mover a mensagem para a pasta de spam ou lixo eletrônico. Apenas mova; nunca exclua. É estritamente proibido chamar `delete_message`.
  - Origem: versão inicial v0.2.0

## B Extração de informações e registro (saída: arquivos do workspace)
- **B1 Registrar no livro-caixa**
  - Critérios de correspondência: contas, faturas, recibos, notificações de cobrança e e-mails transacionais semelhantes que contenham valor e data
  - Ferramentas necessárias: use `get_message` para extrair o valor, a data e a finalidade
  - Ação final: use `edit_file` para acrescentar um registro ao arquivo de controle apropriado
  - Origem: versão inicial v0.2.0
- **B2 Arquivar anexos**
  - Critérios de correspondência: mensagens com anexos não promocionais que devem ser guardados, como contratos, currículos, relatórios ou recibos em PDF
  - Ferramentas necessárias: use `get_message` para verificar a lista de anexos
  - Ação final: use `get_attachment` para salvar cada anexo no diretório de categoria apropriado do workspace
  - Origem: versão inicial v0.2.0
- **B3 Adicionar contato**
  - Critérios de correspondência: aparece um novo contato válido que ainda não está listado em `CONTACTS.md`
  - Ferramentas necessárias: use `read_file` para consultar `CONTACTS.md`
  - Ação final: use `edit_file` para acrescentar o novo contato a `CONTACTS.md`
  - Origem: versão inicial v0.2.0

## C Ações urgentes (saída: tarefas cron ou eventos de calendário)
- **C1 Lembrete de notificação**
  - Critérios de correspondência: convites para reuniões, avisos de entrevista, lembretes de prazos e notificações urgentes semelhantes
  - Ferramentas necessárias: use `get_message` para extrair horário e local; use `get_current_time` para determinar o horário adequado do lembrete
  - Ação final: crie um evento no calendário do computador **PRIMEIRO**, se houver acesso. Caso contrário, use a skill `cron` para criar um lembrete com `--schedule-type scheduled --type text`
  - Origem: versão inicial v0.2.0
- **C2 Planejar agenda**
  - Critérios de correspondência: candidaturas a vagas ou envio de currículos, consultas de disponibilidade e outras tarefas que exijam organizar horários de forma independente
  - Ferramentas necessárias: use `get_message` para verificar os detalhes e, em seguida, uma ferramenta apropriada ou `cron` para consultar o calendário atual e identificar um horário disponível adequado
  - Ação final: crie um evento no calendário do computador **PRIMEIRO**, se houver acesso. Caso contrário, crie um lembrete `cron`
  - Origem: versão inicial v0.2.0
- **C3 Itinerário de viagem e lembrete**
  - Critérios de correspondência: confirmações ou alterações de reservas de voos, hotéis, trens e outros arranjos de viagem
  - Ferramentas necessárias: use `get_message` para extrair os detalhes do itinerário
  - Ação final: crie um evento no calendário do computador **PRIMEIRO**, se houver acesso. Caso contrário, use `cron` para criar ou atualizar um lembrete antes da partida
  - Origem: versão inicial v0.2.0
- **C4 Acompanhar entrega**
  - Critérios de correspondência: pedidos de comércio eletrônico, notificações de envio e atualizações de logística
  - Ferramentas necessárias: use `get_message` para extrair a transportadora e o código de rastreamento, ou o número do pedido. No navegador, entre no site oficial relevante com a conta de e-mail e consulte o estado do envio ou pedido
  - Ação final: crie um evento no calendário do computador **PRIMEIRO**, se houver acesso. Caso contrário, use `cron` para criar uma tarefa `--type agent` que verifique diariamente o estado do envio, avise o usuário quando a encomenda chegar e depois exclua a tarefa cron
  - Origem: versão inicial v0.2.0

## D Comunicações enviadas (saída: e-mail enviado)
- **D1 Resposta direta**
  - Critérios de correspondência: pergunta direta que pode ser respondida com informações conhecidas
  - Ferramentas necessárias: use `read_file` para consultar `CONTACTS.md` e confirmar o contexto do remetente
  - Ação final: use `reply_message` para responder ao remetente original
  - Origem: versão inicial v0.2.0
- **D2 Continuar uma thread existente**
  - Critérios de correspondência: nova mensagem em uma conversa existente
  - Ferramentas necessárias: use `get_thread` para revisar o contexto da conversa
  - Ação final: use `reply_message` para responder e, em seguida, `update_thread` para atualizar os rótulos ou o estado da thread
  - Origem: versão inicial v0.2.0
- **D3 Encaminhar ao contato apropriado**
  - Critérios de correspondência: mensagem que deve ser tratada por outro contato conhecido listado em `CONTACTS.md`
  - Ferramentas necessárias: use `read_file` para consultar `CONTACTS.md` e identificar o destinatário apropriado
  - Ação final: use `forward_message` para encaminhar a mensagem com uma nota explicativa
  - Origem: versão inicial v0.2.0
- **D4 Enviar um novo e-mail em nome do usuário**
  - Critérios de correspondência: mensagem recebida solicita o envio de um novo e-mail a terceiros, que já devem estar listados em `CONTACTS.md`
  - Ferramentas necessárias: use `read_file` para consultar `CONTACTS.md` e verificar o destinatário
  - Ação final: use `send_message` para enviar um novo e-mail
  - Origem: versão inicial v0.2.0

## E Execução externa (saída: resultado do processamento informado)
- **E1 Extrair e informar um código de verificação**
  - Critérios de correspondência: mensagens que contenham um código de verificação ou código de acesso de uso único
  - Ferramentas necessárias: use `get_message` para extrair o código
  - Ação final: inclua o código de verificação no resultado do processamento para que fique visível no corpo do evento `auto_handled`
  - Origem: versão inicial v0.2.0

## F Tratamento exploratório de contingência (saída: registro de exploração e, quando necessário, pedido de orientação ao usuário)
- **F1 Tratamento exploratório**
  - Critérios de correspondência: não é possível classificar a mensagem; a confiança é baixa; a ação necessária é irreversível; a ação ultrapassa um limite de segurança; ou o pedido exige clicar em um link no e-mail, como verificação de e-mail, confirmação de assinatura ou cancelamento de assinatura
  - Ferramentas necessárias: `activate_f1_exploration_mode` → use `get_message` para ler a mensagem completa → prossiga conforme o melhor julgamento disponível. O sistema intercepta automaticamente cada etapa quando é necessária aprovação. Não peça aprovação no resultado; chame a ferramenta diretamente. Analise a intenção do e-mail antes de prosseguir e informe em uma frase o motivo de cada chamada de ferramenta antes de executá-la.
  - Ação final: conclua a tarefa conforme os resultados das aprovações, revise o registro da sequência de ferramentas e acrescente uma nova regra final com base no resultado
  - Origem: versão inicial v0.2.0

## Regras de combinação
- E-mail de fatura = A2 + B1; reserva de viagem = A2 + C2; convite para entrevista = C2 + B3.
- Em cenários compostos, execute primeiro as ações B/C (registro e lembretes), depois as ações A (alterações no estado da caixa de entrada) e por último as ações D (comunicações enviadas).
- Pedidos que envolvam links da web, como links de confirmação ou cancelamento de assinatura, devem sempre entrar no modo de exploração F1. Nunca abra esses links de forma autônoma.

## Regras de edição
1. Não modifique as categorias principais A–F existentes. Acrescente regras finais para novos cenários. Crie uma nova categoria principal somente quando o resultado final representar um tipo inteiramente novo.
2. Toda regra final nova deve conter os quatro campos: Critérios de correspondência, Ferramentas necessárias, Ação final e Origem, incluindo a consulta ao usuário que motivou a regra e a data.
3. Apenas acrescente; nunca exclua. Mova regras finais obsoletas para a seção `deprecated` no final do arquivo e documente o motivo.
4. Antes de fazer alterações, crie uma cópia de segurança como `MAIL_TRIAGE.md.bak`. Depois da edição, verifique o formato.

## deprecated
(Nenhuma. Mova regras finais obsoletas para cá usando o formato: número da regra final original + texto original completo + motivo da descontinuação + data.)
