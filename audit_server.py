import json
import os
import socket
import sqlite3
import ssl
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

BASE_DIR = os.path.expanduser("~/samaritan")
DB_PATH = os.path.join(BASE_DIR, "samaritan.db")
REPORT_DIR = os.path.join(BASE_DIR, "reports")
ENV_PATH = os.path.join(BASE_DIR, ".env")
ALLOWLIST = {"127.0.0.1", "localhost"}
PORTS = {
    21: "FTP",
    22: "SSH",
    80: "HTTP",
    443: "HTTPS",
    8080: "HTTP-ALT",
    8081: "SAMARITAN-UI",
    8082: "AUDIT-BRIDGE",
    8083: "HARDENED-UI",
}
SEC_HEADERS = [
    "content-security-policy",
    "x-frame-options",
    "x-content-type-options",
    "strict-transport-security",
    "referrer-policy",
]


def load_env_file():
    if not os.path.exists(ENV_PATH):
        return
    with open(ENV_PATH, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


def init_db():
    os.makedirs(REPORT_DIR, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS audits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                target TEXT NOT NULL,
                risk INTEGER NOT NULL,
                header_score INTEGER NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )


def get_previous_risk(target: str):
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute(
            "SELECT risk FROM audits WHERE target = ? ORDER BY id DESC LIMIT 1",
            (target,),
        ).fetchone()
    return row[0] if row else None


def send_telegram_alert(message: str):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = json.dumps({"chat_id": chat_id, "text": message}).encode()
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=4):
            return True
    except Exception:
        return False


def banner_grab(host: str, port: int) -> str:
    try:
        with socket.create_connection((host, port), timeout=0.6) as s:
            s.settimeout(0.6)
            if port in (80, 8080, 8081, 8082, 8083):
                s.sendall(b"HEAD / HTTP/1.0\r\nHost: localhost\r\n\r\n")
            data = s.recv(128).decode(errors="ignore").strip()
            return data.splitlines()[0][:80] if data else PORTS.get(port, "OPEN")
    except Exception:
        return PORTS.get(port, "OPEN")


def scan_ports(host: str):
    open_ports = []
    for port, svc in PORTS.items():
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.45)
            if s.connect_ex((host, port)) == 0:
                open_ports.append(
                    {"port": port, "service": svc, "banner": banner_grab(host, port)}
                )
    return open_ports


def inspect_tls(host: str, port: int = 443):
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((host, port), timeout=3.0) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                cert = ssock.getpeercert()
                proto = ssock.version()
                not_after = cert.get("notAfter", "")
                exp_dt = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z").replace(
                    tzinfo=timezone.utc
                )
                days_left = (exp_dt - datetime.now(timezone.utc)).days
                issuer = dict(x[0] for x in cert.get("issuer", []))
                return {
                    "ok": True,
                    "protocol": proto,
                    "daysLeft": days_left,
                    "issuer": issuer.get("organizationName") or issuer.get("commonName") or "N/A",
                }
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}


def analyze_cookies(cookie_headers):
    issues = []
    for raw in cookie_headers:
        low = raw.lower()
        name = raw.split("=", 1)[0].strip() or "cookie"
        missing = []
        if "httponly" not in low:
            missing.append("HttpOnly")
        if "secure" not in low:
            missing.append("Secure")
        if "samesite" not in low:
            missing.append("SameSite")
        if missing:
            issues.append({"cookie": name, "missing": missing})
    return issues


def save_audit(target: str, risk: int, header_score: int, payload: dict):
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.execute(
            "INSERT INTO audits (created_at, target, risk, header_score, payload_json) VALUES (?, ?, ?, ?, ?)",
            (now, target, risk, header_score, json.dumps(payload)),
        )
        audit_id = cur.lastrowid
    report_path = os.path.join(REPORT_DIR, f"poc_audit_{audit_id}.json")
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump({"id": audit_id, "createdAt": now, **payload}, f, indent=2, ensure_ascii=False)
    return audit_id, report_path


def audit_url(target: str):
    parsed = urllib.parse.urlparse(target)
    host = (parsed.hostname or "127.0.0.1").lower()
    scheme = (parsed.scheme or "http").lower()
    port = parsed.port or (443 if scheme == "https" else 80)

    if scheme not in ("http", "https"):
        return {"error": "Esquema inválido (use http ou https)"}

    findings = []
    score = 0
    headers_lower = {}
    cookie_headers = []
    fingerprint = {}

    try:
        req = urllib.request.Request(target, headers={"User-Agent": "APS-Cyber-Sentinel/1.1"})
        with urllib.request.urlopen(req, timeout=4) as resp:
            headers_lower = {k.lower(): v for k, v in resp.headers.items()}
            cookie_headers = resp.headers.get_all("Set-Cookie") or []
            fingerprint = {
                "server": resp.headers.get("Server", "N/A"),
                "xPoweredBy": resp.headers.get("X-Powered-By", "N/A"),
            }
            findings.append({"sev": "info", "title": f"HTTP {resp.status}", "detail": "Resposta recebida."})
    except Exception as e:
        findings.append({"sev": "med", "title": "Conexão HTTP", "detail": str(e)[:120]})

    for h in SEC_HEADERS:
        if h in headers_lower:
            score += 20
        else:
            findings.append({"sev": "med", "title": f"Ausente: {h}", "detail": "Cabeçalho não encontrado."})

    cookie_issues = analyze_cookies(cookie_headers)
    for ci in cookie_issues:
        findings.append(
            {
                "sev": "med",
                "title": f"Cookie sem flags: {ci['cookie']}",
                "detail": "Faltando " + ", ".join(ci["missing"]),
            }
        )

    tls = None
    if scheme == "https":
        tls = inspect_tls(host, port)
        if tls.get("ok"):
            findings.append(
                {
                    "sev": "info" if tls["daysLeft"] > 15 else "high",
                    "title": f"TLS {tls['protocol']} ({tls['daysLeft']}d)",
                    "detail": f"Emissor: {tls['issuer']}",
                }
            )
        else:
            findings.append({"sev": "high", "title": "Falha TLS", "detail": tls.get("error", "Erro")})
    else:
        findings.append({"sev": "med", "title": "Sem HTTPS", "detail": "Tráfego sem criptografia TLS."})

    open_ports = scan_ports(host) if host in ALLOWLIST else []
    risk = max(
        5,
        min(
            95,
            (100 - score) // 2
            + len(open_ports) * 8
            + len(cookie_issues) * 5
            + (0 if scheme == "https" else 12),
        ),
    )

    prev_risk = get_previous_risk(target)
    regression = prev_risk is not None and risk > prev_risk
    if regression:
        findings.append(
            {
                "sev": "high",
                "title": "Regressão de risco",
                "detail": f"Subiu de {prev_risk}% para {risk}% no alvo.",
            }
        )

    payload = {
        "brand": "APS Tech Solutions // APS Cyber Sentinel",
        "target": target,
        "headerScore": score,
        "risk": risk,
        "previousRisk": prev_risk,
        "regression": regression,
        "fingerprint": fingerprint,
        "cookieIssues": cookie_issues,
        "tls": tls,
        "openPorts": open_ports,
        "findings": findings,
    }
    audit_id, report_path = save_audit(target, risk, score, payload)
    payload["auditId"] = audit_id
    payload["reportFile"] = report_path

    alert_sent = False
    if risk >= 70 or regression:
        motivo = "REGRESSÃO" if regression else "RISCO CRÍTICO"
        alert_sent = send_telegram_alert(
            f"@TheMachineAlertsBot | {motivo} {risk}% (anterior: {prev_risk}%) em {target} (Audit #{audit_id})"
        )
    payload["telegramAlertSent"] = alert_sent
    return payload


ALLOWED_ORIGINS = {
    "http://127.0.0.1:8081",
    "https://aps-cyber-sentinel.surge.sh",
    "https://aps-cyber-sentinel.onrender.com",
    "https://making-addition-expenditure-knit.trycloudflare.com",
}

class Handler(BaseHTTPRequestHandler):
    def _cors_origin(self):
        ext = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")
        if ext:
            ALLOWED_ORIGINS.add(ext)
        origin = self.headers.get("Origin", "")
        if origin in ALLOWED_ORIGINS or origin.endswith(".trycloudflare.com") or origin.endswith(".surge.sh"): return origin
        return "http://127.0.0.1:8081"

    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", self._cors_origin())
        self.send_header("Vary", "Origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", self._cors_origin())
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        if parsed.path == "/health":
            return self._send(
                200,
                {
                    "ok": True,
                    "allowlist": sorted(ALLOWLIST),
                    "telegramConfigured": bool(
                        os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")
                    ),
                },
            )
        if parsed.path == "/audit":
            target = qs.get("url", ["http://127.0.0.1:8081"])[0]
            return self._send(200, audit_url(target))
        if parsed.path == "/ports":
            host = qs.get("host", ["127.0.0.1"])[0].lower()
            if host not in ALLOWLIST:
                return self._send(403, {"error": "Alvo fora da ALLOWLIST autorizada"})
            return self._send(200, {"host": host, "open": scan_ports(host)})
        if parsed.path == "/report":
            raw_id = qs.get("id", [""])[0]
            if not raw_id.isdigit():
                return self._send(400, {"error": "ID inválido"})
            path = os.path.join(REPORT_DIR, f"poc_audit_{int(raw_id)}.json")
            if not os.path.isfile(path):
                return self._send(404, {"error": "Relatório não encontrado"})
            with open(path, "r", encoding="utf-8") as rf:
                return self._send(200, json.load(rf))
        if parsed.path == "/history":
            with sqlite3.connect(DB_PATH) as conn:
                rows = conn.execute(
                    "SELECT id, created_at, target, risk, header_score FROM audits ORDER BY id DESC LIMIT 20"
                ).fetchall()
            return self._send(
                200,
                [
                    {"id": r[0], "createdAt": r[1], "target": r[2], "risk": r[3], "headerScore": r[4]}
                    for r in rows
                ],
            )
        self._send(404, {"error": "Not found"})

    def log_message(self, *args):
        return


if __name__ == "__main__":
    load_env_file()
    init_db()
    host = os.environ.get("HOST", "0.0.0.0" if os.environ.get("RENDER") else "127.0.0.1")
    port = int(os.environ.get("PORT", "8082"))
    HTTPServer((host, port), Handler).serve_forever()
