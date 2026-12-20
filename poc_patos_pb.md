# PoC de Segurança Cibernética Defensiva — APS Cyber Sentinel (APS Tech Solutions)

- **Proponente:** Anderson Pereira Silva — APS Tech Solutions (Patos-PB)
- **Escopo:** Diagnóstico passivo/defensivo de perímetro (cabeçalhos HTTP, validade TLS/SSL, exposição de portas em ambiente autorizado e trilha de auditoria).
- **Entregáveis:**
  1. Inventário de headers de segurança e score de risco.
  2. Verificação de certificado TLS (emissor, protocolo e dias restantes).
  3. Banner grabbing e portas abertas em alvos aprovados por escrito.
  4. Relatório JSON/Markdown arquivado (`~/samaritan/reports/`) + histórico SQLite (`samaritan.db`).
  5. Encaminhamento de alertas críticos via bot institucional (`@TheMachineAlertsBot`).
- **Observação de contratação:** Esta PoC não substitui SIEM corporativo nem dispensa habilitação fiscal/CNPJ e conformidade com a LGPD para contratação pública.
