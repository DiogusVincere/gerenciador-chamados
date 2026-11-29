# Suporte TI — Telefonia & Internet (Guia de Chamados + Controle Modular de Ativos)

Sistema web local, 100% modular e configurável sem código, projetado para equipes de **Suporte de TI (Telefonia Móvel e Internet)**.

## Principais Funcionalidades
1. **Motor 100% Modular (Zero Hardcoding):** Crie e edite pela interface seus próprios **Tipos de Ativo** (Celular, Chip SIM, Modem 4G/5G, Notebook...), **Campos Personalizados**, **Status**, **Hierarquias em Árvore** (Setores, Unidades, Operadoras) e **Roteiros (Layouts) de Chamado** com arrastar-e-soltar (`SortableJS`).
2. **Controle de Ativos (+1.000 itens):** Busca rápida paginada no servidor (pesquisando inclusive dentro do JSON de campos dinâmicos como IMEI, ICCID e Linha), filtros, linha do tempo de movimentações (*Entrega, Devolução, Manutenção, Troca, Baixa*) e upload local de fotos/termos PDF.
3. **Guia Passo a Passo de Chamados & Motor de Regras (A, B e C):**
   - Vínculo de **múltiplos ativos** no mesmo atendimento (ex.: `1 Aparelho Celular` + `1 Chip SIM` + `1 Modem`).
   - **Regra C (Trava de Fase):** Impede avançar de fase se houver tarefa obrigatória desmarcada ou campo obrigatório em branco.
   - **Regras A e B (Automação Chamado -> Ativos):** Ao concluir uma fase, o sistema atualiza sozinho o status, o usuário recebedor e o setor dos ativos vinculados e grava no histórico de movimentações de cada equipamento.
4. **Backup, Exportação Excel/CSV, Etiquetas QR Code e Rede Local:**
   - Exportação e importação de layouts em `.json`.
   - Exportação de relatórios para **Excel (`.xlsx`)** e **CSV**.
   - Cópia de segurança instantânea do banco SQLite (modo WAL).
   - Gerador visual de etiquetas QR Code para impressão e acesso via celular no Wi-Fi.

---

## Como Rodar no Windows (10 / 11)

1. Baixe ou clone este repositório:
   ```powershell
   git clone https://github.com/DiogusVincere/gerenciador-chamados.git
   cd gerenciador-chamados
   ```
2. Dê dois cliques no arquivo **`iniciar.bat`** (ele cria o ambiente virtual `.venv`, instala as dependências e inicia o servidor na porta `8000`).
3. Acesse no navegador:
   - **No PC:** `http://localhost:8000`
   - **No Celular / Outros PCs na mesma rede:** Veja o IP e o QR Code na aba **Backup & Rede** (`/armazenamento`).
