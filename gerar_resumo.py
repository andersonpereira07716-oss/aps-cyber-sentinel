import glob
import json
import os
from datetime import datetime

reports_dir = os.path.expanduser("~/samaritan/reports")
files = sorted(glob.glob(os.path.join(reports_dir, "poc_audit_*.json")), key=os.path.getmtime)

if not files:
    raise SystemExit("Nenhum relatório poc_audit_*.json encontrado em ~/samaritan/reports/")

latest_path = files[-1]
with open(latest_path, "r", encoding="utf-8") as f:
    data = json.load(f)

target = data.get("target", "N/A")
risk = data.get("risk", "N/A")
score = data.get("headerScore", "N/A")
audit_id = data.get("id", data.get("auditId", "N/A"))
created_at = data.get("createdAt", datetime.now().isoformat())
ports = data.get("openPorts", [])
findings = data.get("findings", [])
tls = data.get("tls")

md_lines = [
    "# Resumo Executivo — APS Cyber Sentinel",
    "",
    f"- **Organização:** APS Tech Solutions",
    f"- **Auditoria ID:** #{audit_id}",
    f"- **Data/Hora:** {created_at}",
    f"- **Alvo:** `{target}`",
    f"- **Índice de Risco:** {risk}%",
    f"- **Pontuação de Cabeçalhos:** {score}%",
    f"- **Alerta Crítico (@TheMachineAlertsBot):** {'Sim' if (data.get('telegramAlertSent') or data.get('regression') or (isinstance(risk,(int,float)) and risk>=70)) else 'Não'}",
    "",
    "## Portas Expostas",
]

if ports:
    for p in ports:
        md_lines.append(f"- `{p.get('port')}/tcp` ({p.get('service', 'OPEN')}) — {p.get('banner', '')}")
else:
    md_lines.append("- Nenhuma porta registada no relatório.")

md_lines += ["", "## Achados Principais"]
if findings:
    for item in findings:
        sev = str(item.get("sev", "info")).upper()
        md_lines.append(f"- **[{sev}]** {item.get('title', '')}: {item.get('detail', '')}")
else:
    md_lines.append("- Sem achados detalhados.")

if isinstance(tls, dict):
    md_lines += [
        "",
        "## TLS / Certificado",
        f"- Estado: {'OK' if tls.get('ok') else 'Falha'}",
        f"- Detalhe: {tls.get('protocol') or tls.get('error', 'N/A')}",
    ]

md_path = os.path.join(reports_dir, "resumo_executivo.md")
html_path = os.path.join(reports_dir, "resumo_executivo.html")

md_text = "\n".join(md_lines) + "\n"
with open(md_path, "w", encoding="utf-8") as f:
    f.write(md_text)

html_body = "<br>".join(
    line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    for line in md_lines
)
html_text = (
    "<!doctype html><html lang='pt-PT'><head><meta charset='utf-8'>"
    "<title>Resumo Executivo — APS Cyber Sentinel</title>"
    "<style>body{font-family:monospace;background:#0b0f14;color:#e6edf3;padding:24px;line-height:1.5}</style>"
    f"</head><body>{html_body}</body></html>"
)
with open(html_path, "w", encoding="utf-8") as f:
    f.write(html_text)

print(f"Fonte: {latest_path}")
print(f"Gerados: {md_path} e {html_path}")
