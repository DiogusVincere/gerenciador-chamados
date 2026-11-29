# PROMPTS_PARA_OUTRA_IA.md — Guia de Comandos para Você Controlar as IAs

Este arquivo foi feito para **você (usuário)** ter controle total sobre qual IA executa cada etapa.
Você pode trocar o modelo de IA no seletor do Antigravity, abrir uma nova conversa no Antigravity ou até usar outra ferramenta de IA apontada para a pasta `d:\Antigravity\gerenciador-chamados`.

Basta **copiar e colar** o bloco correspondente à etapa que você quer que a IA faça!

---

## Como usar
1. Escolha no seletor qual IA você quer usar para a etapa atual.
2. Copie o texto da etapa abaixo e envie no chat.
3. A IA vai ler automaticamente o `AGENTS.md` (manual completo de arquitetura) e o `PROGRESSO_ETAPAS.md` (onde a anterior parou), programar a etapa, testar e atualizar o progresso.

---

## Prompt para a ETAPA 1 (Fundação + Tipos de Ativo, Campos e Hierarquias)
```text
Leia integralmente os arquivos AGENTS.md e PROGRESSO_ETAPAS.md na raiz do projeto.
Execute agora APENAS a ETAPA 1, seguindo rigorosamente a arquitetura, o esquema das 9 tabelas SQLite (com modo WAL) e a árvore de arquivos definidos no AGENTS.md.

O que você deve entregar funcionando na Etapa 1:
1. config.json, requirements.txt, iniciar.bat e app/config_loader.py.
2. app/database.py criando todas as 9 tabelas do SQLite em modo WAL e inserindo um seed inicial editável focado em Telefonia e Internet (Tipos de ativo iniciais: "Aparelho Celular", "Chip SIM / Linha", "Modem / Roteador 4G-5G", "Notebook / PC", com seus campos dinâmicos como IMEI, ICCID, Número da Linha, Operadora, Patrimônio, etc., hierarquias iniciais de exemplo e 3 modelos de chamado iniciais no banco).
3. Download ou criação local dos scripts de frontend em app/static/vendor/ (com fallback CDN no base.html) + base.html responsivo com seletor rápido de Técnico da equipe no topo + dashboard.html inicial.
4. Módulo completo de Configuração (app/modules/configuracao/ e app/templates/configuracao/):
   - Criar, editar e excluir Tipos de Ativo.
   - Criar, editar, excluir e reordenar (arrastar-e-soltar com SortableJS) os Campos Dinâmicos e Status de cada Tipo de Ativo.
   - Criar, editar, excluir e reordenar Hierarquias (ex: Localização/Setor, Operadoras).
   - Editar a lista de Técnicos da equipe e caminho de dados.
5. Teste se a aplicação sobe sem erros, atualize o arquivo PROGRESSO_ETAPAS.md com tudo o que foi feito e me explique em linguagem simples como rodar e testar no Windows.
```

---

## Prompt para a ETAPA 2 (Controle de Ativos +1.000 itens, Movimentações e Anexos)
```text
Leia integralmente os arquivos AGENTS.md e PROGRESSO_ETAPAS.md na raiz do projeto para entender o que já foi construído na Etapa 1.
Execute agora APENAS a ETAPA 2 (Módulo de Controle de Ativos em app/modules/ativos/ e app/templates/ativos/).
IMPORTANTE: Quero ver o que você está fazendo em tempo real! Crie/edite um arquivo por vez, anunciando no chat e na barra de foco exatamente qual arquivo está criando ou editando naquele momento e explicando em 1 frase simples o que está fazendo nele.

O que você deve entregar funcionando na Etapa 2:
1. Listagem de ativos preparada para +1.000 itens: busca rápida no servidor (pesquisando em tag_code, display_name, current_holder e dentro do JSON custom_data), filtros por Tipo de Ativo, Status e Hierarquia, e paginação no servidor (25 ou 50 por página) usando HTMX.
2. Cadastro e Edição de Ativos com formulário 100% dinâmico: ao escolher o Tipo de Ativo (ex: Celular, Chip SIM, Modem), o formulário renderiza automaticamente os campos configurados no fields_schema daquele tipo.
3. Registro de Movimentações Rápidas e completas (Entrega, Devolução, Manutenção, Troca, Baixa) alterando status, usuário atual e localização, registrando o Técnico responsável e gravando no histórico (asset_movements).
4. Ficha detalhada do Ativo com Linha do Tempo de todas as movimentações (incluindo se veio de um chamado) e upload/listagem/visualização de Anexos e Fotos locais (salvos em dados/anexos/).
5. Teste a aplicação, atualize o PROGRESSO_ETAPAS.md com o handoff completo e me explique em linguagem simples como testar tudo.
```

---

## Prompt para a ETAPA 3 (Construtor Visual de Modelos/Layouts de Chamado e Regras A, B e C)
```text
Leia integralmente os arquivos AGENTS.md e PROGRESSO_ETAPAS.md na raiz do projeto para entender o estado atual das Etapas 1 e 2.
Execute agora APENAS a ETAPA 3 (Módulo Construtor de Modelos/Layouts de Chamado em app/modules/modelos_chamado/ e app/templates/modelos_chamado/).

O que você deve entregar funcionando na Etapa 3:
1. Listagem dos Modelos (Layouts) de Chamado com opções de Criar Novo, Editar, Duplicar e Excluir.
2. Construtor Visual Interativo de Layout (respeitando exatamente o formato structure_json especificado no AGENTS.md):
   - Definir papéis de ativos esperados no atendimento (ex: "Aparelho", "Chip SIM", "Modem").
   - Adicionar, editar, remover e reordenar Fases arrastando e soltando (SortableJS funcionando em mouse e toque mobile).
   - Dentro de cada fase: adicionar, editar, remover e reordenar Tarefas do checklist (com opção de tarefa obrigatória e dica/passo a passo de ajuda).
   - Dentro de cada fase: adicionar Campos da Fase (ex: texto, número, data, seleção, sim/não, seletor de hierarquia) com opção de campo obrigatório (Regra C).
   - Dentro de cada fase: Configurador Visual de Regras Automáticas (Regras A e B) — permitir criar regras do tipo "Ao concluir esta fase -> No ativo vinculado [Todos ou Papel específico] -> Mudar status para [X] e/ou copiar campo da fase para Usuário Atual / Localização do ativo e gravar movimentação".
3. Teste a aplicação, atualize o PROGRESSO_ETAPAS.md com o handoff completo e me explique em linguagem simples como testar o construtor de layouts.
```

---

## Prompt para a ETAPA 4 (Execução de Chamados: Checklist Passo a Passo + Vínculo Múltiplo + Motor de Regras)
```text
Leia integralmente os arquivos AGENTS.md e PROGRESSO_ETAPAS.md na raiz do projeto para verificar tudo o que foi construído nas Etapas 1, 2 e 3.
Execute agora APENAS a ETAPA 4 (Módulo de Execução de Chamados e Motor de Regras em app/modules/chamados/, app/templates/chamados/ e atualização do app/templates/dashboard.html).

O que você deve entregar funcionando na Etapa 4:
1. Painel Inicial (Dashboard) vivo: botão de "Novo Atendimento", cartões dos chamados em andamento com barra de progresso da fase atual, contadores de ativos por tipo/status e últimas movimentações.
2. Abertura de Chamado: escolher o Layout/Modelo, informar o Número do Chamado externo, solicitante, título/resumo e vincular 1 ou múltiplos ativos existentes (ex: buscar e vincular 1 Aparelho Celular + 1 Chip SIM + 1 Modem indicando o papel de cada um), com opção de vincular/desvincular ativos também durante o atendimento.
3. Tela Guiada de Atendimento (Passo a Passo por Fase):
   - Exibição clara da fase atual, barra de progresso, dicas/textos de ajuda expansíveis.
   - Marcação instantânea (HTMX) das tarefas do checklist, preenchimento dos campos da fase e anotações.
   - Upload de fotos/anexos diretamente no chamado.
4. Motor de Regras (app/modules/chamados/rules_engine.py):
   - Regra C (Trava de Fase): impedir conclusão da fase se houver tarefa obrigatória desmarcada ou campo obrigatório vazio, exibindo alerta claro ao técnico.
   - Regras A e B (Automação Ativos <-> Chamado): ao concluir a fase, atualizar automaticamente o status, usuário atual e/ou localização dos ativos vinculados conforme regras da fase e gravar no histórico de movimentações do ativo (asset_movements) referenciando o ticket_id.
5. Teste a aplicação, atualize o PROGRESSO_ETAPAS.md com o handoff completo e me explique em linguagem simples como testar um atendimento do início ao fim.
```

---

## Prompt para a ETAPA 5 (Export/Import JSON de Layouts, Excel/CSV, Backup, QR Code e Guia de Rede)
```text
Leia integralmente os arquivos AGENTS.md e PROGRESSO_ETAPAS.md na raiz do projeto para verificar tudo o que foi construído nas Etapas 1 a 4.
Execute agora APENAS a ETAPA 5 (Módulo de Armazenamento, Exportações, Etiquetas QR Code e Guia de Rede em app/modules/armazenamento/ e app/templates/armazenamento/).

O que você deve entregar funcionando na Etapa 5:
1. Exportação e Importação de Layouts (Modelos de Chamado e Tipos de Ativo) em arquivo .json, permitindo baixar um layout para compartilhar/guardar e importar um arquivo .json criando ou atualizando modelos.
2. Exportação completa de dados para Excel (.xlsx com openpyxl) e CSV:
   - Exportar Ativos (incluindo as colunas dinâmicas do JSON expandidas na planilha!).
   - Exportar Histórico de Movimentações.
   - Exportar Histórico de Chamados.
3. Painel de Backup Local: botão para gerar cópia de segurança instantânea do banco SQLite (usando a API segura sqlite3.Connection.backup) + listagem dos backups existentes na pasta dados/backups/ com botão para baixar.
4. Gerador de Etiquetas QR Code para Ativos: selecionar ativos (ou filtrar por tipo/lote) e gerar uma página pronta para impressão com QR Code, código/patrimônio e nome do ativo.
5. Tela "Acesso na Rede & Ajuda": detectar e mostrar na tela o IP local atual do PC (ex: http://192.168.x.x:8000) com um QR Code na tela para o técnico abrir no celular imediatamente, além de um guia passo a passo didático na própria interface explicando:
   - Como liberar a porta 8000 no Firewall do Windows (com o comando pronto para copiar).
   - Como fixar o IP local no Windows.
   - Como configurar o NSSM para iniciar junto com o Windows.
   - Como instalar e usar o Tailscale para acessar de fora da empresa.
6. Teste tudo, marque todas as etapas como concluídas no PROGRESSO_ETAPAS.md e entregue o resumo final completo.
```

---

## Prompt Bônus: Pedir para o Arquiteto Revisar o Trabalho de Outra IA
*(Use este prompt comigo sempre que outra IA terminar uma etapa e você quiser que eu audite se ela fez tudo certo)*
```text
Leia o PROGRESSO_ETAPAS.md e revise todos os arquivos criados/alterados na última etapa. Verifique se a outra IA seguiu 100% do AGENTS.md, rode um teste rápido no servidor para confirmar que não há erros e me diga em linguagem simples se está aprovado ou se você precisou corrigir algum detalhe.
```
