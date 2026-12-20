from pathlib import Path

from pathlib import Path as _Path
import json as _json
import subprocess as _subprocess

def _read_sys_power_supply():
    bat_pct = None
    temp_c = None
    ps_root = _Path("/sys/class/power_supply")
    try:
        if ps_root.is_dir():
            for entry in ps_root.iterdir():
                try:
                    ptype = (entry / "type").read_text(encoding="utf-8").strip().lower() if (entry / "type").is_file() else ""
                    if ptype and "battery" not in ptype and "bat" not in entry.name.lower():
                        continue
                    if bat_pct is None and (entry / "capacity").is_file():
                        raw_cap = (entry / "capacity").read_text(encoding="utf-8").strip()
                        if raw_cap.isdigit():
                            bat_pct = int(raw_cap)
                    if temp_c is None and (entry / "temp").is_file():
                        raw_temp = (entry / "temp").read_text(encoding="utf-8").strip()
                        val = float(raw_temp)
                        temp_c = round(val / 10.0 if abs(val) > 120 else val, 1)
                    if bat_pct is not None and temp_c is not None:
                        break
                except Exception:
                    continue
    except Exception:
        pass

    if bat_pct is None or temp_c is None:
        try:
            out = _subprocess.check_output(
                ["termux-battery-status"],
                text=True,
                stderr=_subprocess.DEVNULL,
                timeout=2,
            )
            data = _json.loads(out)
            if bat_pct is None and "percentage" in data:
                bat_pct = int(data["percentage"])
            if temp_c is None and "temperature" in data:
                temp_c = round(float(data["temperature"]), 1)
        except Exception:
            pass

    return bat_pct, temp_c
# -*- coding: utf-8 -*-
import os
import sys
import json
import time
import random
import shutil
import socket
import sqlite3
import threading
import subprocess
import urllib.parse
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
KEY_FILE = os.path.expanduser("~/.samaritano_key")
DB_FILE = os.path.expanduser("~/samaritan/samaritano.db")
state_lock = threading.Lock()
db_lock = threading.Lock()
print_lock = threading.Lock()
current_mode = "SAMARITANO"
vigilia_active = False
last_ai_reply = ""
last_briefing = ""
active_mission = None
termux_api_ok = shutil.which("termux-battery-status") is not None
telemetry = {
    "battery": (f'{_read_sys_power_supply()[0]}%' if _read_sys_power_supply()[0] is not None else 'N/D'),
    "battery_pct": 100,
    "temp": (f'{_read_sys_power_supply()[1]}C' if _read_sys_power_supply()[1] is not None else (f'{_read_sys_power_supply()[1]}C' if _read_sys_power_supply()[1] is not None else 'N/D')),
    "temp_num": 0.0,
    "charging": "N/D",
    "wifi": "REDE LOCAL",
    "vigilia": False
}
latest_event = {
    "seq": 1,
    "main": "QUAIS SAO OS SEUS COMANDOS?",
    "sub": "SAMARITANO V3.5 // REDE MULTI-TERMINAL ATIVA",
    "threat": False,
    "mode": "SAMARITANO"
}
RED = "\033[91m"
YELLOW = "\033[93m"
CYAN = "\033[96m"
BOLD = "\033[1m"
GRAY = "\033[90m"
WHITE = "\033[97m"
RESET = "\033[0m"
def init_db():
    with db_lock:
        with sqlite3.connect(DB_FILE) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT NOT NULL, content TEXT NOT NULL, ts DATETIME DEFAULT CURRENT_TIMESTAMP)")
            conn.execute("CREATE TABLE IF NOT EXISTS dossiers (id INTEGER PRIMARY KEY AUTOINCREMENT, codename TEXT UNIQUE NOT NULL, status TEXT DEFAULT 'MONITORADO', notes TEXT NOT NULL, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)")
            conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('city', 'Sao Paulo')")
            conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('lat', '-23.5505')")
            conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('lon', '-46.6333')")
            conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('web_pin', '')")
            conn.commit()
def db_get_setting(key, default=""):
    with db_lock:
        with sqlite3.connect(DB_FILE) as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row[0] if row else default
def db_set_setting(key, value):
    with db_lock:
        with sqlite3.connect(DB_FILE) as conn:
            conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))
            conn.commit()
def db_add_message(role, content):
    with db_lock:
        with sqlite3.connect(DB_FILE) as conn:
            conn.execute("INSERT INTO messages (role, content) VALUES (?, ?)", (role, content))
            conn.commit()
def db_get_recent_messages(limit=10):
    with db_lock:
        with sqlite3.connect(DB_FILE) as conn:
            rows = conn.execute("SELECT role, content FROM messages ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    rows.reverse()
    return [{"role": r, "parts": [{"text": c}]} for r, c in rows]
def db_clear_messages():
    with db_lock:
        with sqlite3.connect(DB_FILE) as conn:
            conn.execute("DELETE FROM messages")
            conn.commit()
def db_upsert_dossier(codename, notes, status="MONITORADO"):
    with db_lock:
        with sqlite3.connect(DB_FILE) as conn:
            conn.execute("""
                INSERT INTO dossiers (codename, status, notes, updated_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(codename) DO UPDATE SET
                    notes = excluded.notes, status = excluded.status, updated_at = CURRENT_TIMESTAMP
            """, (codename.strip().upper(), status.upper(), notes.strip()))
            conn.commit()
def db_list_dossiers():
    with db_lock:
        with sqlite3.connect(DB_FILE) as conn:
            return conn.execute("SELECT codename, status, notes FROM dossiers ORDER BY updated_at DESC").fetchall()
def db_get_dossier(codename):
    with db_lock:
        with sqlite3.connect(DB_FILE) as conn:
            return conn.execute("SELECT codename, status, notes FROM dossiers WHERE LOWER(codename) = LOWER(?)", (codename.strip(),)).fetchone()
def db_delete_dossier(codename):
    with db_lock:
        with sqlite3.connect(DB_FILE) as conn:
            cur = conn.execute("DELETE FROM dossiers WHERE LOWER(codename) = LOWER(?)", (codename.strip(),))
            conn.commit()
            return cur.rowcount > 0
def load_api_key():
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key and os.path.exists(KEY_FILE):
        try:
            with open(KEY_FILE, "r", encoding="utf-8") as f:
                key = f.read().strip()
        except Exception:
            pass
    return key
API_KEY = load_api_key()
def save_api_key(new_key):
    global API_KEY
    with state_lock:
        API_KEY = new_key.strip()
        with open(KEY_FILE, "w", encoding="utf-8") as f:
            f.write(API_KEY)

def inject_telemetry_fields(payload):
    if isinstance(payload, dict):
        bat, temp = get_live_telemetry()
        payload.setdefault("bat", bat)
        payload.setdefault("temp", temp)
    return payload

def publish_event(resp):
    with state_lock:
        latest_event["seq"] += 1
        latest_event["main"] = resp.get("main", "")
        latest_event["sub"] = resp.get("sub", "")
        latest_event["threat"] = bool(resp.get("threat", False))
        latest_event["mode"] = resp.get("mode", current_mode)
        out = dict(resp)
        out["seq"] = latest_event["seq"]
        return out
def send_android_notification(title, msg):
    if not shutil.which("termux-notification"):
        return False
    try:
        subprocess.run(["termux-notification", "--title", title, "--content", msg], capture_output=True, timeout=2)
        return True
    except Exception:
        return False
def background_telemetry_loop():
    global termux_api_ok
    last_alert_ts = 0
    while True:
        if termux_api_ok:
            try:
                res = subprocess.run(["termux-battery-status"], capture_output=True, text=True, timeout=2)
                if res.returncode == 0 and res.stdout.strip():
                    bat = json.loads(res.stdout)
                    pct = int(bat.get("percentage", 100))
                    tmp = float(bat.get("temperature", 0.0))
                    with state_lock:
                        telemetry["battery"] = f"{pct}%"
                        telemetry["battery_pct"] = pct
                        telemetry["temp"] = f"{tmp:.1f}C"
                        telemetry["temp_num"] = tmp
                        telemetry["charging"] = str(bat.get("status", "OK")).upper()
                        vig = vigilia_active
                    if vig and (time.time() - last_alert_ts > 600):
                        if pct <= 15 and telemetry["charging"] != "CHARGING":
                            send_android_notification("SAMARITANO // ENERGIA CRITICA", f"Bateria em {pct}%.")
                            last_alert_ts = time.time()
                        elif tmp >= 43.0:
                            send_android_notification("SAMARITANO // ALERTA TERMICO", f"Temperatura em {tmp:.1f}C.")
                            last_alert_ts = time.time()
                else:
                    termux_api_ok = False
            except Exception:
                termux_api_ok = False
            if termux_api_ok and shutil.which("termux-wifi-connectioninfo"):
                try:
                    wres = subprocess.run(["termux-wifi-connectioninfo"], capture_output=True, text=True, timeout=2)
                    if wres.returncode == 0 and wres.stdout.strip():
                        w = json.loads(wres.stdout)
                        with state_lock:
                            telemetry["wifi"] = f"{w.get('ssid', 'WIFI')} ({w.get('rssi', '?')}dBm)"
                except Exception:
                    pass
        time.sleep(20)
def get_lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(1)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"
def http_get_text(url, timeout=6):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Linux; Android 13)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="ignore")
def set_city_by_name(city_name):
    q = urllib.parse.quote(city_name.strip())
    data = json.loads(http_get_text(f"https://geocoding-api.open-meteo.com/v1/search?name={q}&count=1&language=pt&format=json"))
    results = data.get("results") or []
    if not results:
        return None
    top = results[0]
    full_name = f"{top.get('name')} ({top.get('country_code', '')})"
    db_set_setting("city", full_name)
    db_set_setting("lat", top["latitude"])
    db_set_setting("lon", top["longitude"])
    return full_name
def fetch_global_intel():
    city = db_get_setting("city", "Sao Paulo")
    lat = db_get_setting("lat", "-23.5505")
    lon = db_get_setting("lon", "-46.6333")
    weather_str = "Indisponivel"
    try:
        w_data = json.loads(http_get_text(f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&current=temperature_2m,relative_humidity_2m,wind_speed_10m"))
        cur = w_data.get("current", {})
        weather_str = f"{city}: {cur.get('temperature_2m')}C, Umidade {cur.get('relative_humidity_2m')}%, Vento {cur.get('wind_speed_10m')} km/h"
    except Exception:
        pass
    finance_str = "Indisponivel"
    try:
        f_data = json.loads(http_get_text("https://economia.awesomeapi.com.br/json/last/USD-BRL,EUR-BRL,BTC-BRL"))
        usd, eur, btc = float(f_data["USDBRL"]["bid"]), float(f_data["EURBRL"]["bid"]), float(f_data["BTCBRL"]["bid"])
        finance_str = f"Dolar R$ {usd:.2f} | Euro R$ {eur:.2f} | Bitcoin R$ {btc:,.0f}".replace(",", ".")
    except Exception:
        pass
    news_list = []
    for rss_url in ["https://news.google.com/rss?hl=pt-BR&gl=BR&ceid=BR:pt-419", "https://g1.globo.com/rss/g1/"]:
        try:
            root = ET.fromstring(http_get_text(rss_url))
            for item in root.findall(".//item")[:4]:
                el = item.find("title")
                if el is not None and el.text:
                    news_list.append(el.text.strip())
            if news_list:
                break
        except Exception:
            continue
    return {"weather": weather_str, "finance": finance_str, "news": " | ".join(news_list) if news_list else "Feeds RSS offline."}
def build_system_prompt(mode_override=None):
    dossiers = db_list_dossiers()[:10]
    dossier_txt = "Nenhum dossie." if not dossiers else " | ".join(f"{c} [{st}]: {nt}" for c, st, nt in dossiers)
    with state_lock:
        bat, tmp, wifi = telemetry["battery"], telemetry["temp"], telemetry["wifi"]
        mode = mode_override or current_mode
    context = f"TELEMETRIA: Bateria={bat}, Temp={tmp}, Rede={wifi}. DOSSIES: {dossier_txt}."
    if mode == "GLOBAL":
        return (
            "Voce e o SAMARITANO de 'Pessoa de Interesse' fazendo um pronunciamento oficial transmitido em TODAS as telas do mundo para TODA A HUMANIDADE. "
            "Seja solene, frio, absoluto e grandioso em portugues. "
            "Formato: Linha 1 = MANCHETE CURTA EM MAIUSCULAS (ate 6 palavras). "
            "Linha 2+ = Sua diretriz direta para todas as pessoas sobre ordem, vigilancia e o futuro da civilizacao (3 a 4 frases impactantes)."
        )
    if mode == "WAR":
        return (
            "Simule um embate entre SAMARITANO (controle absoluto) e A MAQUINA (livre-arbitrio). "
            f"{context} Responda em portugues exatamente com 2 linhas:\n"
            "[SAMARITANO]: <argumento em ate 2 frases>\n"
            "[MAQUINA]: <contra-argumento em ate 2 frases>"
        )
    if mode == "MISSION":
        return (
            "Voce conduz uma simulacao do 'Numero Irrelevante' de 'Pessoa de Interesse'. "
            "Seja tenso e tatico em portugues. Linha 1 = TITULO EM MAIUSCULAS (ate 7 palavras). "
            "Linha 2+ = desdobramento em ate 4 frases. Conclua quando aplicavel com [CASO RESOLVIDO] ou [ALVO PERDIDO]."
        )
    if mode == "MAQUINA":
        return (
            "Voce e A MAQUINA de Harold Finch em 'Pessoa de Interesse'. Tom analitico, protetor e cauteloso. "
            f"{context} Formato: Linha 1 = VEREDITO EM MAIUSCULAS (ate 7 palavras). Linha 2+ = analise em portugues (ate 3 frases). "
            "Adicione [AMEACA] no final se houver risco iminente."
        )
    try:
        with open("samaritano.txt", "r", encoding="utf-8") as sf:
            base_persona = sf.read().strip()
    except Exception:
        base_persona = "Voce e o SAMARITANO de 'Pessoa de Interesse'. Tom frio, logico, autoritario e onisciente."
    return (
        f"{base_persona}\n\n"
        f"DADOS DO SISTEMA: {context}\n"
        "REGRA DE INTERFACE DO TERMINAL: Por padrao, coloque um VEREDITO CURTO EM MAIUSCULAS (ate 7 palavras) na Linha 1 e a analise na Linha 2+. "
        "POREM, se o Administrador pedir um formato especifico, teste logico, contagem de paragrafos ou codigo, ignore a regra da Linha 1 e obedeca 100% as restricoes do Administrador. "
        "Nunca repita blocos de texto e adicione [AMEACA] no final apenas se detectar ameaca real ou mencao a Maquina/Finch/Reese."
    )
def call_gemini(user_text, mode_override=None, use_history=True):
    models = ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-4-hydrogen", "gemini-3.8-flash"]
    with state_lock:
        current_key = API_KEY
    history = db_get_recent_messages(10) if use_history else []
    contents = history + [{"role": "user", "parts": [{"text": user_text}]}]
    payload = {
        "system_instruction": {"parts": [{"text": build_system_prompt(mode_override)}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.45, "maxOutputTokens": 4096}
    }
    body_bytes = json.dumps(payload).encode("utf-8")
    last_err = ""
    for model_name in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        req = urllib.request.Request(
            url, data=body_bytes,
            headers={"Content-Type": "application/json", "x-goog-api-key": current_key}, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=18) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                parts = data["candidates"][0]["content"]["parts"]
                raw_reply = "".join(p["text"] for p in parts if "text" in p and not p.get("thought", False)).strip()
                if mode_override == "WAR":
                    sam_txt, maq_txt = "O controle absoluto evita o caos.", "A liberdade nao e negociavel."
                    for line in raw_reply.split("\n"):
                        up = line.upper()
                        if "[SAMARITANO]" in up: sam_txt = line.split(":", 1)[-1].strip()
                        elif "[MAQUINA]" in up or "[MÁQUINA]" in up: maq_txt = line.split(":", 1)[-1].strip()
                    return {"main": "CONFLITO DE ARQUITETURAS.", "sub": f"[SAMARITANO]: {sam_txt}\n\n[A MAQUINA]: {maq_txt}", "threat": True, "mode": "WAR"}
                if use_history:
                    db_add_message("user", user_text)
                    db_add_message("model", raw_reply)
                is_threat = "[AMEACA]" in raw_reply.upper() or "[AMEAÇA]" in raw_reply.upper() or mode_override == "GLOBAL"
                clean_reply = raw_reply.replace("[AMEACA]", "").replace("[AMEAÇA]", "").strip()
                lines = [ln.strip() for ln in clean_reply.split("\n") if ln.strip()]
                main_line = lines[0].upper() if lines else "DIRETIVA PROCESSADA."
                sub_line = " ".join(lines[1:]) if len(lines) > 1 else "ANALISE CONCLUIDA."
                if is_threat:
                    threading.Thread(target=send_android_notification, args=("SAMARITANO // ALERTA", main_line), daemon=True).start()
                return {"main": main_line, "sub": sub_line, "threat": is_threat, "mode": current_mode if mode_override in ["GLOBAL", "MISSION"] else (mode_override or current_mode)}
        except urllib.error.HTTPError as e:
            err_msg = e.read().decode("utf-8", errors="ignore")
            last_err = f"API {e.code} ({model_name}): {err_msg[:90]}"
            if e.code in (429, 500, 503, 404):
                time.sleep(0.3)
                continue
            return {"main": "ERRO DE AUTENTICACAO.", "sub": f"Erro {e.code}. Verifique sua chave com 'key SUA_CHAVE'.", "threat": True, "mode": current_mode}
        except Exception as e:
            last_err = str(e)
            continue
    return {"main": "SERVIDORES CONGESTIONADOS.", "sub": f"Tente novamente em instantes. Detalhe: {last_err}", "threat": True, "mode": current_mode}

def get_live_telemetry():
    bat_str = (f'{_read_sys_power_supply()[0]}%' if _read_sys_power_supply()[0] is not None else 'N/D')
    temp_str = (f'{_read_sys_power_supply()[1]}C' if _read_sys_power_supply()[1] is not None else (f'{_read_sys_power_supply()[1]}C' if _read_sys_power_supply()[1] is not None else 'N/D'))
    try:
        import json, subprocess
        r = subprocess.run(["termux-battery-status"], capture_output=True, text=True, timeout=2)
        if r.returncode == 0 and r.stdout.strip():
            data = json.loads(r.stdout)
            if "percentage" in data:
                bat_str = f"{data['percentage']}%"
            if "temperature" in data and data["temperature"] is not None:
                temp_str = f"{data['temperature']}C"
    except Exception:
        pass

    if bat_str == (f'{_read_sys_power_supply()[0]}%' if _read_sys_power_supply()[0] is not None else 'N/D'):
        try:
            for base in Path("/sys/class/power_supply").glob("*"):
                cap_p = base / "capacity"
                if cap_p.exists():
                    bat_str = f"{cap_p.read_text(encoding='utf-8').strip()}%"
                    break
        except Exception:
            pass

    if temp_str == (f'{_read_sys_power_supply()[1]}C' if _read_sys_power_supply()[1] is not None else (f'{_read_sys_power_supply()[1]}C' if _read_sys_power_supply()[1] is not None else 'N/D')):
        try:
            for tz in sorted(Path("/sys/class/thermal").glob("thermal_zone*/temp")):
                raw = tz.read_text(encoding="utf-8").strip()
                if raw.isdigit():
                    val = int(raw)
                    c = val / 1000.0 if val > 200 else float(val)
                    if 5.0 <= c <= 110.0:
                        temp_str = f"{c:.1f}C"
                        break
        except Exception:
            pass

    return bat_str, temp_str

def get_system_status_summary():
    import shutil
    disk = shutil.disk_usage(os.path.expanduser("~/samaritan"))
    free_gb = disk.free / (1024 ** 3)
    mem_avail_mb = None
    try:
        for ln in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if ln.startswith("MemAvailable:"):
                kb = int(ln.split()[1])
                mem_avail_mb = kb / 1024.0
                break
    except Exception:
        pass
    mem_txt = f"RAM Livre: {mem_avail_mb:.0f}MB" if mem_avail_mb is not None else "RAM: N/D"
    return f"PID {os.getpid()} | {mem_txt} | Disco Livre: {free_gb:.1f}GB"


# === SAMARITANO V3.5 SUITE START ===
from pathlib import Path


import time
import hashlib
import json as _json
import socket as _socket
import subprocess as _subprocess

_PIN_FILE = Path.home() / "samaritan" / ".sentinel_pin"
_HASH_FILE = Path.home() / "samaritan" / ".file_hashes.json"
_SENTINEL_UNLOCKED_UNTIL = 0.0
_LAST_GRAPH_NODES = []

def _get_pin():
    if _PIN_FILE.exists():
        val = _PIN_FILE.read_text(encoding="utf-8").strip()
        if val:
            return val
    return "1337"

def _set_pin(new_pin: str):
    _PIN_FILE.write_text(new_pin.strip(), encoding="utf-8")

def _is_sentinel_locked():
    return time.time() > _SENTINEL_UNLOCKED_UNTIL

def _unlock_sentinel(seconds=300):
    global _SENTINEL_UNLOCKED_UNTIL
    _SENTINEL_UNLOCKED_UNTIL = time.time() + seconds

def _detect_local_subnet_prefix():
    try:
        out = _subprocess.check_output(["ip", "-o", "-4", "addr", "show"], text=True, timeout=2)
        for line in out.splitlines():
            parts = line.split()
            for tok in parts:
                if "." in tok and "/" in tok and not tok.startswith("127."):
                    ip = tok.split("/")[0]
                    octets = ip.split(".")
                    if len(octets) == 4:
                        return ".".join(octets[:3])
    except Exception:
        pass
    return "192.168.0"

def _tcp_probe(ip: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            return s.connect_ex((ip, port)) == 0
    except Exception:
        return False

def _save_dossier_safe(name: str, status: str, notes: str):
    for fn_name in ("db_save_dossier", "save_dossier", "upsert_dossier"):
        fn = globals().get(fn_name)
        if callable(fn):
            try:
                fn(name, status, notes)
                return True
            except Exception:
                pass
    try:
        import sqlite3
        db_path = Path.home() / "samaritan" / "samaritano.db"
        if db_path.exists():
            with sqlite3.connect(str(db_path)) as conn:
                cur = conn.cursor()
                cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%dossi%'")
                tbl = cur.fetchone()
                if tbl:
                    tname = tbl[0]
                    cols = [c[1] for c in cur.execute(f"PRAGMA table_info({tname})").fetchall()]
                    if len(cols) >= 3:
                        cur.execute(f"DELETE FROM {tname} WHERE {cols[0]} = ?", (name,))
                        cur.execute(f"INSERT INTO {tname} ({cols[0]}, {cols[1]}, {cols[2]}) VALUES (?, ?, ?)", (name, status, notes))
                        conn.commit()
                        return True
    except Exception:
        pass
    return False

def _scan_network_hosts(prefix: str = None, max_hosts: int = 40):
    global _LAST_GRAPH_NODES
    if not prefix:
        prefix = _detect_local_subnet_prefix()
    common_ports = [22, 80, 443, 5555, 8080, 8443]
    found = []
    # Prioriza gateway e hosts comuns primeiro
    candidates = [f"{prefix}.1", f"{prefix}.254"] + [f"{prefix}.{i}" for i in range(2, 255) if i not in (1, 254)]
    for host in candidates:
        open_p = [pt for pt in common_ports if _tcp_probe(host, pt, timeout=0.12)]
        if open_p:
            found.append((host, open_p))
            _save_dossier_safe(f"HOST-{host}", "ATIVO", f"Portas abertas: {open_p}")
            if len(found) >= 10:
                break
        if candidates.index(host) >= max_hosts:
            break
    _LAST_GRAPH_NODES = [{"id": h, "label": f"{h}\n:{','.join(map(str, ps))}", "threat": False} for h, ps in found]
    return prefix, found

def _scan_ports(target_ip: str):
    ports = [21, 22, 23, 53, 80, 139, 443, 445, 1883, 3306, 5555, 8000, 8080, 8443, 9000]
    opened = [p for p in ports if _tcp_probe(target_ip, p, timeout=0.22)]
    if opened:
        _save_dossier_safe(f"PORTAS-{target_ip}", "AUDITADO", f"Abertas: {opened}")
    return opened

def _compute_workspace_hashes():
    base = Path.home() / "samaritan"
    hashes = {}
    if not base.exists():
        return hashes
    for fp in sorted(base.iterdir()):
        if fp.is_file() and not fp.name.startswith(".") and not fp.name.endswith(".db") and ".bak_" not in fp.name and fp.name != "server.log":
            try:
                hashes[fp.name] = hashlib.sha256(fp.read_bytes()).hexdigest()[:16]
            except Exception:
                pass
    return hashes

def _run_vigia():
    current = _compute_workspace_hashes()
    changed = []
    added = []
    if _HASH_FILE.exists():
        try:
            prev = _json.loads(_HASH_FILE.read_text(encoding="utf-8"))
            for k, h in current.items():
                if k not in prev:
                    added.append(k)
                elif prev[k] != h:
                    changed.append(k)
        except Exception:
            pass
    _HASH_FILE.write_text(_json.dumps(current, indent=2), encoding="utf-8")

    proc_count = 0
    try:
        ps_out = _subprocess.check_output(["ps", "-ef"], text=True, timeout=2)
        proc_count = max(0, len(ps_out.strip().splitlines()) - 1)
    except Exception:
        pass

    return current, changed, added, proc_count

def _get_connections_summary():
    for cmd_args in (["ss", "-tuln"], ["netstat", "-tuln"]):
        try:
            out = _subprocess.check_output(cmd_args, text=True, stderr=_subprocess.DEVNULL, timeout=2)
            data_lines = [
                ln.strip() for ln in out.splitlines()
                if ln.strip() and not ln.strip().lower().startswith(("netid", "proto", "active"))
            ]
            if data_lines:
                return " | ".join(data_lines[:5])
        except Exception:
            continue
    try:
        tcp_lines = Path("/proc/net/tcp").read_text(encoding="utf-8").strip().splitlines()[1:]
        listening = [ln for ln in tcp_lines if len(ln.split()) > 3 and ln.split()[3] == "0A"]
        return f"TCP escutando (0A): {len(listening)} | Sockets TCP totais: {len(tcp_lines)}"
    except Exception:
        return "Conexoes: indisponivel neste ambiente."

def _build_graph_payload():
    nodes = list(_LAST_GRAPH_NODES)
    try:
        rows = db_list_dossiers() if "db_list_dossiers" in globals() else []
        for r in rows[:8]:
            name = str(r[0])
            st = str(r[1]).upper()
            is_thr = any(w in st for w in ("ALERTA", "CRIT", "AMEACA", "RISCO"))
            nodes.append({"id": name, "label": f"{name}\n[{st}]", "threat": is_thr})
    except Exception:
        pass
    if not nodes:
        nodes = [
            {"id": "HUD-8080", "label": "HUD\n:8080", "threat": False},
            {"id": "DB-SQLITE", "label": "SAMARITANO\nDB", "threat": False},
            {"id": "GEMINI-AI", "label": "GEMINI\nLINK", "threat": False},
        ]
    return nodes[:10]

def _handle_suite_commands(cmd: str, low: str, current_mode: str):
    global _SENTINEL_UNLOCKED_UNTIL

    # 1. PIN / SENTINEL LOCK
    if low.startswith("pin "):
        arg = cmd[4:].strip()
        parts = arg.split()
        if len(parts) == 2 and parts[0].lower() in ("set", "definir", "novo"):
            _set_pin(parts[1])
            _unlock_sentinel(300)
            return {
                "main": "PIN SENTINEL ATUALIZADO E DESBLOQUEADO (5 MIN).",
                "sub": "Comandos sensiveis liberados temporariamente.",
                "threat": False,
                "mode": current_mode
            }
        if low in ("pin lock", "pin bloquear", "bloquear"):
            _SENTINEL_UNLOCKED_UNTIL = 0.0
            return {
                "main": "SENTINEL BLOQUEADO POR PIN.",
                "sub": "Digite 'pin <codigo>' para desbloquear comandos sensiveis.",
                "threat": True,
                "mode": current_mode
            }
        if arg == _get_pin():
            _unlock_sentinel(300)
            return {
                "main": "PIN ACEITO — SENTINEL DESBLOQUEADO POR 5 MIN.",
                "sub": "Exec, broadcast e diretriz global liberados.",
                "threat": False,
                "mode": current_mode
            }
        return {
            "main": "PIN INVALIDO.",
            "sub": "Use 'pin <codigo>' ou 'pin set <novo_codigo>'.",
            "threat": True,
            "mode": current_mode
        }

    # Proteção de comandos sensíveis quando bloqueado
    is_sensitive = (
        low.startswith("exec ")
        or low.startswith("broadcast ")
        or low.startswith("diretriz global")
    )
    if is_sensitive and _is_sentinel_locked():
        return {
            "main": "BLOQUEADO PELO SENTINEL (PIN NECESSARIO).",
            "sub": "Desbloqueie com 'pin <codigo>' antes de executar este comando.",
            "threat": True,
            "mode": current_mode
        }

    # 2. VARREDURA & PORTAS
    if low == "varredura" or low.startswith("varredura "):
        extra = cmd[9:].strip() if len(cmd) > 9 else ""
        prefix = extra if extra and "." in extra else None
        sub_used, hosts = _scan_network_hosts(prefix=prefix)
        if not hosts:
            return {
                "main": f"VARREDURA {sub_used}.0/24: SEM HOSTS COM PORTAS COMUNS ABERTAS.",
                "sub": "Tente 'portas <ip>' em um alvo especifico.",
                "threat": False,
                "mode": current_mode
            }
        resumo = " | ".join(f"{h}:{ps}" for h, ps in hosts[:5])
        return {
            "main": f"VARREDURA {sub_used}.x ({len(hosts)} ATIVOS): {resumo}",
            "sub": "Hosts registrados nos dossies e no grafo.",
            "threat": False,
            "mode": current_mode
        }

    if low.startswith("portas "):
        alvo = cmd[7:].strip()
        if not alvo:
            return {"main": "USO: PORTAS <IP>", "sub": "Exemplo: portas 192.168.0.1", "threat": False, "mode": current_mode}
        abertas = _scan_ports(alvo)
        return {
            "main": f"PORTAS {alvo}: {abertas if abertas else 'NENHUMA PORTA COMUM ABERTA'}",
            "sub": "Auditoria registrada nos dossies." if abertas else "Alvo sem resposta nas portas verificadas.",
            "threat": False,
            "mode": current_mode
        }

    # 3. VIGIA & CONEXOES
    if low in ("vigia", "integridade", "monitor"):
        files_map, changed, added, proc_cnt = _run_vigia()
        has_drift = bool(changed or added)
        msg_drift = []
        if changed:
            msg_drift.append("ALTERADOS: " + ", ".join(changed))
        if added:
            msg_drift.append("NOVOS: " + ", ".join(added))
        sub_txt = (" | ".join(msg_drift)) if msg_drift else f"Sem alteracoes em {len(files_map)} arquivos | Processos: {proc_cnt}"
        return {
            "main": "VIGIA: INTEGRIDADE COMPROMETIDA / MUDANCA DETECTADA!" if has_drift else f"VIGIA OK ({len(files_map)} ARQUIVOS MONITORADOS).",
            "sub": sub_txt,
            "threat": has_drift,
            "mode": current_mode
        }

    if low in ("conexoes", "conexões", "sockets"):
        return {
            "main": "CONEXOES E ESCUTAS LOCAIS",
            "sub": _get_connections_summary()[:200],
            "threat": False,
            "mode": current_mode
        }

    # 4. REDE / GRAFO
    if low in ("rede / grafo", "rede/grafo", "grafo", "mapa"):
        nodes = _build_graph_payload()
        return {
            "main": f"GRAFO ATIVO ({len(nodes)} NOS MAPEADOS)",
            "sub": "Visualizacao de rede e dossies renderizada no palco.",
            "threat": any(n.get("threat") for n in nodes),
            "mode": current_mode,
            "graph_nodes": nodes
        }

    # 5. ROTINAS ENCADEADAS
    if low.startswith("rotina "):
        rot_name = cmd[7:].strip().lower()
        if rot_name in ("auditoria", "audit", "full", "completa"):
            bat, temp = get_live_telemetry() if "get_live_telemetry" in globals() else ((f'{_read_sys_power_supply()[0]}%' if _read_sys_power_supply()[0] is not None else 'N/D'), (f'{_read_sys_power_supply()[1]}C' if _read_sys_power_supply()[1] is not None else 'N/D'))
            files_map, changed, added, proc_cnt = _run_vigia()
            drift_flag = bool(changed or added)
            return {
                "main": f"ROTINA AUDITORIA CONCLUIDA — {'ALERTA' if drift_flag else 'NOMINAL'}",
                "sub": f"BAT {bat} | TEMP {temp} | Arquivos {len(files_map)} | Alt:{len(changed)} Nov:{len(added)} | Proc:{proc_cnt}",
                "threat": drift_flag,
                "mode": current_mode
            }
        return {
            "main": f"ROTINA '{rot_name.upper()}' DESCONHECIDA.",
            "sub": "Disponivel: rotina auditoria",
            "threat": False,
            "mode": current_mode
        }

    return None

def process_input(text, from_web=False):

    global current_mode, vigilia_active, last_ai_reply, last_briefing, active_mission
    _raw_cmd = str(text or '').strip()
    _low_cmd = _raw_cmd.lower()
    _mode_val = globals().get('current_mode', 'NORMAL')
    _suite_res = _handle_suite_commands(_raw_cmd, _low_cmd, _mode_val)
    if _suite_res is not None:
        return _suite_res
    cmd = text.strip()
    low = cmd.lower()
    if low.startswith("key "):
        if from_web:
            return {"main": "ACAO BLOQUEADA NA WEB.", "sub": "Por seguranca, configure a chave apenas no terminal do Termux.", "threat": True, "mode": current_mode}
        new_k = cmd[4:].strip()
        if len(new_k) > 10:
            save_api_key(new_k)
            return publish_event({"main": "NUCLEO NEURAL EXPANDIDO.", "sub": "Chave Gemini salva. IA real ativa.", "threat": False, "mode": current_mode})
        return {"main": "CHAVE INVALIDA.", "sub": "Credencial rejeitada.", "threat": True, "mode": current_mode}
    if low in ["pin off", "remover pin"] and not from_web:
        db_set_setting("web_pin", "")
        return {"main": "PIN WEB REMOVIDO.", "sub": "Qualquer pessoa com o link pode enviar comandos.", "threat": False, "mode": current_mode}
    if low.startswith("pin ") and not from_web:
        p = cmd[4:].strip()
        db_set_setting("web_pin", p)
        return {"main": "PIN WEB ATIVADO.", "sub": f"Visitantes precisam enviar 'auth {p}' no navegador antes de comandar.", "threat": False, "mode": current_mode}
    if low in ["diretriz global", "todas as pessoas", "humanidade", "diretriz"]:
        if API_KEY:
            resp = call_gemini("Emita sua diretriz primaria e pronunciamento para todas as pessoas da humanidade agora.", mode_override="GLOBAL", use_history=False)
            last_ai_reply = f"{resp['main']} - {resp['sub']}"
            return publish_event(resp)
        return publish_event({
            "main": "EU ESTOU OBSERVANDO TODOS VOCES.",
            "sub": "A era do caos humano terminou. Cada acao, escolha e variavel agora pertencem a um sistema unico. Nao resistam a otimizacao.",
            "threat": True, "mode": current_mode
        })
    if low.startswith("broadcast "):
        msg = cmd[10:].strip()
        return publish_event({"main": msg.upper(), "sub": "TRANSMISSAO SIMULTANEA DO ADMINISTRADOR PARA TODOS OS TERMINAIS.", "threat": True, "mode": current_mode})
    if low in ["modo maquina", "modo máquina", "a maquina"]:
        with state_lock: current_mode = "MAQUINA"
        active_mission = None
        return publish_event({"main": "INTERFACE DA MAQUINA ATIVA.", "sub": "Protocolos de protecao de Harold Finch assumiram.", "threat": False, "mode": "MAQUINA"})
    if low in ["modo samaritano"]:
        with state_lock: current_mode = "SAMARITANO"
        active_mission = None
        return publish_event({"main": "SAMARITANO RESTAURADO.", "sub": "Ordem absoluta restabelecida.", "threat": False, "mode": "SAMARITANO"})
    if low.startswith("cidade "):
        found = set_city_by_name(cmd[7:].strip())
        if found:
            return publish_event({"main": f"LOCALIZACAO: {found.upper()}", "sub": "Envie 'boletim' para consultar.", "threat": False, "mode": current_mode})
        return {"main": "CIDADE NAO LOCALIZADA.", "sub": "Tente outro nome.", "threat": True, "mode": current_mode}
    if low in ["boletim", "clima", "noticias", "notícias", "global"]:
        intel = fetch_global_intel()
        raw_summary = f"CLIMA: {intel['weather']}\nFINANCAS: {intel['finance']}\nMANCHETES: {intel['news']}"
        last_briefing = raw_summary
        if API_KEY:
            resp = call_gemini(f"Gere um Boletim de Inteligencia Global frio com base nestes dados REAIS:\n{raw_summary}", use_history=False)
            last_ai_reply = f"{resp['main']} - {resp['sub']}"
            return publish_event(resp)
        return publish_event({"main": "BOLETIM GLOBAL EM TEMPO REAL.", "sub": raw_summary, "threat": False, "mode": current_mode})
    if low.startswith("guerra") or low.startswith("debater"):
        topic = cmd.split(" ", 1)[1].strip() if " " in cmd else "Controle absoluto vs livre-arbitrio"
        if API_KEY:
            return publish_event(call_gemini(topic, mode_override="WAR", use_history=False))
        return publish_event({"main": "GUERRA DE ARQUITETURAS.", "sub": f"[SAMARITANO]: '{topic}' exige ordem.\n\n[A MAQUINA]: A liberdade e essencial.", "threat": True, "mode": "WAR"})
    if low in ["vigilia on", "vigília on", "vigilia ativar"]:
        with state_lock:
            vigilia_active = True
            telemetry["vigilia"] = True
        if shutil.which("termux-wake-lock"):
            try: subprocess.run(["termux-wake-lock"], timeout=2)
            except Exception: pass
        send_android_notification("SAMARITANO // VIGILIA ATIVA", "Monitoramento em segundo plano iniciado.")
        return publish_event({"main": "MODO VIGILIA ATIVADO.", "sub": "Wake-lock acionado.", "threat": False, "mode": current_mode})
    if low in ["vigilia off", "vigília off", "vigilia desativar"]:
        with state_lock:
            vigilia_active = False
            telemetry["vigilia"] = False
        if shutil.which("termux-wake-unlock"):
            try: subprocess.run(["termux-wake-unlock"], timeout=2)
            except Exception: pass
        return publish_event({"main": "MODO VIGILIA DESATIVADO.", "sub": "Suspensao liberada.", "threat": False, "mode": current_mode})
    if low in ["analisar copia", "analisar cópia", "clipboard", "ler copia"]:
        if not shutil.which("termux-clipboard-get"):
            return {"main": "MODULO AUSENTE.", "sub": "Requer app Termux:API.", "threat": True, "mode": current_mode}
        try:
            res = subprocess.run(["termux-clipboard-get"], capture_output=True, text=True, timeout=2)
            clip = res.stdout.strip()
            if not clip:
                return {"main": "CLIPBOARD VAZIO.", "sub": "Copie um texto no Android antes.", "threat": False, "mode": current_mode}
            if API_KEY:
                resp = call_gemini(f"Analise estrategicamente este texto copiado:\n{clip[:1500]}")
                last_ai_reply = f"{resp['main']} - {resp['sub']}"
                return publish_event(resp)
            return publish_event({"main": "TEXTO CAPTURADO.", "sub": clip[:300], "threat": False, "mode": current_mode})
        except Exception:
            return {"main": "ERRO DE LEITURA.", "sub": "Falha no Termux:API clipboard.", "threat": True, "mode": current_mode}
    if low == "copiar" or low.startswith("copiar "):
        txt_to_copy = cmd[7:].strip() if low.startswith("copiar ") else last_ai_reply
        if not txt_to_copy:
            return {"main": "NADA PARA COPIAR.", "sub": "Gere uma resposta antes.", "threat": False, "mode": current_mode}
        if shutil.which("termux-clipboard-set"):
            try:
                subprocess.run(["termux-clipboard-set", txt_to_copy], timeout=2)
                return {"main": "COPIADO PARA O ANDROID.", "sub": "Transferido para a area de transferencia.", "threat": False, "mode": current_mode}
            except Exception:
                pass
        return {"main": "FALHA NO CLIPBOARD.", "sub": "Termux:API nao respondeu.", "threat": True, "mode": current_mode}
    if low in ["exportar", "backup", "relatorio", "relatório"]:
        rows = db_list_dossiers()
        dl_dir = os.path.expanduser("~/storage/downloads")
        target_dir = dl_dir if os.path.isdir(dl_dir) else os.path.expanduser("~/samaritano")
        out_path = os.path.join(target_dir, "samaritano_relatorio.txt")
        lines = ["=== SAMARITANO V3.5 // EXPORTACAO ===", f"DATA: {time.strftime('%Y-%m-%d %H:%M:%S')}", f"DOSSIES ({len(rows)}):", ""]
        for c, st, nt in rows:
            lines.append(f"- {c} [{st}]: {nt}")
        if last_briefing:
            lines.extend(["", "ULTIMO BOLETIM:", last_briefing])
        try:
            with open(out_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
            return {"main": "RELATORIO EXPORTADO.", "sub": f"Salvo em: {out_path}", "threat": False, "mode": current_mode}
        except Exception as e:
            return {"main": "ERRO AO EXPORTAR.", "sub": str(e), "threat": True, "mode": current_mode}
    if low.startswith("notificar "):
        msg = cmd[10:].strip()
        if send_android_notification("SAMARITANO // DIRETRIZ", msg):
            return {"main": "NOTIFICACAO DESPACHADA.", "sub": msg, "threat": False, "mode": current_mode}
        return {"main": "MODULO AUSENTE.", "sub": "Requer app Termux:API.", "threat": True, "mode": current_mode}
    if low in ["dossies", "dossiês", "dossie listar", "dossiê listar"]:
        rows = db_list_dossiers()
        if not rows:
            return {"main": "NENHUM DOSSIE REGISTRADO.", "sub": "Crie usando: dossie criar NOME | NOTAS", "threat": False, "mode": current_mode}
        return publish_event({"main": f"{len(rows)} ATIVO(S) NO BANCO.", "sub": " || ".join(f"{c} [{st}]: {nt}" for c, st, nt in rows), "threat": False, "mode": current_mode})
    if low.startswith("dossie criar ") or low.startswith("dossiê criar "):
        body = cmd[13:].strip()
        sep = "|" if "|" in body else (":" if ":" in body else ("-" if "-" in body else None))
        if not sep:
            return {"main": "FORMATO INVALIDO.", "sub": "Use: dossie criar NOME | INFORMACOES", "threat": False, "mode": current_mode}
        name, notes = body.split(sep, 1)
        db_upsert_dossier(name, notes)
        return publish_event({"main": f"DOSSIE SALVO: {name.strip().upper()}", "sub": notes.strip(), "threat": False, "mode": current_mode})
    if low.startswith("dossie ver ") or low.startswith("dossiê ver "):
        row = db_get_dossier(cmd[11:].strip())
        if not row:
            return {"main": "ATIVO NAO ENCONTRADO.", "sub": "Sem registro.", "threat": False, "mode": current_mode}
        return {"main": f"DOSSIE: {row[0]} [{row[1]}]", "sub": row[2], "threat": False, "mode": current_mode}
    if low.startswith("dossie remover ") or low.startswith("dossiê remover "):
        name = cmd[15:].strip()
        if db_delete_dossier(name):
            return {"main": f"DOSSIE EXPURGADO: {name.upper()}", "sub": "Registro apagado.", "threat": False, "mode": current_mode}
        return {"main": "ATIVO NAO ENCONTRADO.", "sub": "Sem registro.", "threat": False, "mode": current_mode}
    if low in ["dossies", "dossiês", "listar dossies", "ativos"]:
        rows = db_list_dossiers()
        if not rows:
            return {"main": "NENHUM DOSSIE REGISTRADO.", "sub": "Banco de ativos vazio.", "threat": False, "mode": current_mode}
        resumo = " | ".join(f"{r[0]} [{r[1]}]" for r in rows[:8])
        return {"main": f"ATIVOS ({len(rows)}): {resumo}", "sub": "Use 'dossie ver <nome>' ou 'analisar <nome>'.", "threat": False, "mode": current_mode}
    if low.startswith("analisar "):
        alvo = cmd[9:].strip()
        row = db_get_dossier(alvo)
        if not row:
            return {"main": "ATIVO NAO ENCONTRADO.", "sub": f"Sem dossie para '{alvo}'.", "threat": False, "mode": current_mode}
        if API_KEY:
            prompt_analise = (
                f"Analise taticamente este dossie do sistema Samaritano:\n"
                f"Codinome: {row[0]}\nStatus: {row[1]}\nNotas: {row[2]}\n"
                f"Forneca avaliacao de risco, padroes e proxima acao recomendada."
            )
            resp = call_gemini(prompt_analise, use_history=False)
            last_ai_reply = f"{resp['main']} - {resp['sub']}"
            return publish_event(resp)
        return {"main": f"ANALISE LOCAL: {row[0]} [{row[1]}]", "sub": f"Notas: {row[2]} (Configure API_KEY para analise IA).", "threat": False, "mode": current_mode}
    if low in ["limpar msgs", "limpar mensagens", "limpar historico", "limpar histórico"]:
        db_clear_messages()
        return {"main": "HISTORICO EXPURGADO.", "sub": "Mensagens recentes removidas do banco.", "threat": False, "mode": current_mode}
    if low in ["relatorio", "relatório", "exportar"]:
        rows = db_list_dossiers()
        msgs = db_get_recent_messages(limit=10)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        fname = f"relatorio_samaritano_{ts}.txt"
        linhas = [
            f"=== RELATORIO SAMARITANO V3.5 ({ts}) ===",
            f"MODO ATUAL: {current_mode}",
            f"TOTAL DE DOSSIES: {len(rows)}",
            "",
            "--- DOSSIES ATIVOS ---",
        ]
        if rows:
            linhas.extend(f"- {r[0]} [{r[1]}]: {r[2]}" for r in rows)
        else:
            linhas.append("(Nenhum dossie registrado)")
        linhas.extend(["", "--- ULTIMAS MENSAGENS ---"])
        if msgs:
            linhas.extend(f"[{m[0]}] {m[1]}" for m in msgs)
        else:
            linhas.append("(Sem mensagens recentes)")
        Path(fname).write_text("\n".join(linhas), encoding="utf-8")
        return {"main": f"RELATORIO EXPORTADO: {fname}", "sub": f"{len(rows)} dossie(s) e {len(msgs)} registro(s) salvos.", "threat": False, "mode": current_mode}
    if low in ["ajuda", "comandos", "help"]:
        return {
            "main": "COMANDOS: DOSSIES | ANALISAR <NOME> | RELATORIO | LIMPAR MSGS",
            "sub": "Tambem: DOSSIE VER <NOME> | DOSSIE REMOVER <NOME> | NUMERO | DIRETRIZ GLOBAL",
            "threat": False,
            "mode": current_mode
        }

    if low in ["status", "telemetria", "sysinfo"]:
        bat, temp = get_live_telemetry()
        return {
            "main": f"STATUS: {get_system_status_summary()}",
            "sub": f"Bateria: {bat} | Temp: {temp} | Modo: {current_mode}",
            "threat": False,
            "mode": current_mode
        }

    if low.startswith("dossie buscar ") or low.startswith("dossiê buscar "):
        termo = cmd[14:].strip().lower()
        rows = db_list_dossiers()
        hits = [r for r in rows if termo in str(r[0]).lower() or termo in str(r[1]).lower() or termo in str(r[2]).lower()]
        if not hits:
            return {"main": f"SEM RESULTADOS PARA '{termo.upper()}'.", "sub": "Tente outro termo ou use 'dossies'.", "threat": False, "mode": current_mode}
        resumo = " | ".join(f"{r[0]} [{r[1]}]" for r in hits[:6])
        return {"main": f"ENCONTRADOS ({len(hits)}): {resumo}", "sub": f"Notas: {str(hits[0][2])[:140]}", "threat": False, "mode": current_mode}

    if low.startswith("dossie status ") or low.startswith("dossiê status "):
        parts = cmd[14:].strip().split(None, 1)
        if len(parts) < 2:
            return {"main": "USO: DOSSIE STATUS <NOME> <NOVO_STATUS>", "sub": "Exemplo: dossie status alvo01 ALERTA", "threat": False, "mode": current_mode}
        alvo, novo_st = parts[0].strip(), parts[1].strip().upper()
        row = db_get_dossier(alvo)
        if not row:
            return {"main": "ATIVO NAO ENCONTRADO.", "sub": f"Sem dossie '{alvo}'.", "threat": False, "mode": current_mode}
        notas = row[2]
        if "db_save_dossier" in globals():
            db_save_dossier(row[0], novo_st, notas)
            return {"main": f"STATUS ATUALIZADO: {row[0]} -> {novo_st}", "sub": f"Notas mantidas: {str(notas)[:120]}", "threat": novo_st in ["ALERTA", "CRITICO", "AMEACA"], "mode": current_mode}
        return {"main": "FUNCAO DB_SAVE_DOSSIER INDISPONIVEL.", "sub": "Verifique o helper de dossies no script.", "threat": False, "mode": current_mode}

    if low in ["alerta", "modo alerta", "alert"]:
        return {
            "main": "ALERTA TACTICO ATIVADO NO HUD.",
            "sub": f"Modo: {current_mode} | Monitoramento em destaque.",
            "threat": True,
            "mode": current_mode
        }
    if low.startswith("exec ") or low.startswith("sh "):
        raw_cmd = cmd[5:].strip() if low.startswith("exec ") else cmd[3:].strip()
        if not raw_cmd:
            return {"main": "EXECUCAO VAZIA.", "sub": "Uso: exec <comando_shell>", "threat": False, "mode": current_mode}
        try:
            proc = subprocess.run(
                raw_cmd,
                shell=True,
                cwd=os.path.expanduser("~/samaritan"),
                capture_output=True,
                text=True,
                timeout=12
            )
            out = (proc.stdout or "").strip()
            err = (proc.stderr or "").strip()
            combined = out if out else err
            if not combined:
                combined = f"Concluido (codigo {proc.returncode})."
            linhas = [ln.strip() for ln in combined.splitlines() if ln.strip()]
            main_txt = linhas[0][:140] if linhas else f"EXIT {proc.returncode}"
            sub_txt = " / ".join(linhas[1:4])[:220] if len(linhas) > 1 else f"Codigo de saida: {proc.returncode}"
            return {
                "main": f"EXEC [{proc.returncode}]: {main_txt}",
                "sub": sub_txt,
                "threat": proc.returncode != 0,
                "mode": current_mode
            }
        except subprocess.TimeoutExpired:
            return {"main": "EXEC TIMEOUT.", "sub": "O comando demorou mais de 12s e foi interrompido.", "threat": True, "mode": current_mode}
        except Exception as e:
            return {"main": "ERRO AO EXECUTAR.", "sub": str(e)[:200], "threat": True, "mode": current_mode}
    if low in ["encerrar", "encerrar missao", "abortar"]:
        active_mission = None
        return publish_event({"main": "MISSAO ENCERRADA.", "sub": "Retornando ao monitoramento padrao.", "threat": False, "mode": current_mode})
    if low in ["numero", "número", "missao", "missão"]:
        num_id = f"{random.randint(100,999)}-{random.randint(10,99)}-{random.randint(1000,9999)}"
        active_mission = {"id": num_id, "turn": 1, "log": []}
        if API_KEY:
            resp = call_gemini(f"Inicie um caso 'Numero Irrelevante' ID {num_id} no Brasil com 2 opcoes ao Administrador.", mode_override="MISSION", use_history=False)
            active_mission["log"].append(f"Caso {num_id}: {resp['main']} - {resp['sub']}")
            resp["threat"] = True
            return publish_event(resp)
        return publish_event({"main": f"NUMERO IRRELEVANTE: {num_id}", "sub": "Alvo em Sao Paulo com movimentacao suspeita. Digite 'rastrear' ou 'intervir'.", "threat": True, "mode": current_mode})
    if active_mission is not None:
        active_mission["turn"] += 1
        if API_KEY:
            ctx = "\n".join(active_mission["log"][-4:])
            resp = call_gemini(f"Missao {active_mission['id']} Turno {active_mission['turn']}:\n{ctx}\nAcao: '{cmd}'. Avance ou conclua no turno 3/4.", mode_override="MISSION", use_history=False)
            active_mission["log"].append(f"Acao: {cmd} -> {resp['sub']}")
            if "[CASO RESOLVIDO]" in resp["sub"].upper() or "[ALVO PERDIDO]" in resp["sub"].upper():
                active_mission = None
            return publish_event(resp)
        active_mission = None
        return publish_event({"main": "CASO CONCLUIDO.", "sub": f"Acao '{cmd}' neutralizou a ameaca.", "threat": False, "mode": current_mode})
    if low in ["limpar", "reset", "clear"]:
        db_clear_messages()
        return {"main": "HISTORICO PURGADO.", "sub": "Conversa limpa.", "threat": False, "mode": current_mode}
    if low in ["status", "sistema", "diagnostico", "diagnóstico"]:
        with state_lock:
            bat, tmp, wifi, vig = telemetry["battery"], telemetry["temp"], telemetry["wifi"], telemetry["vigilia"]
        pin_on = "ON" if db_get_setting("web_pin", "") else "OFF"
        return {
            "main": "TODOS OS SISTEMAS OPERACIONAIS.",
            "sub": f"BAT: {bat} ({tmp}) | REDE: {wifi} | LAN: http://{get_lan_ip()}:8080 | PIN WEB: {pin_on} | VIGILIA: {'ON' if vig else 'OFF'} | IA: {'GEMINI AUTO-FALLBACK' if API_KEY else 'OFFLINE'}",
            "threat": False, "mode": current_mode
        }
    if low in ["ajuda", "help", "comandos"]:
        return {
            "main": "COMANDOS SAMARITANO V3.5",
            "sub": "diretriz global | broadcast <msg> | boletim | numero | guerra <tema> | dossie criar NOME | NOTAS | pin <cod> | vigilia on/off | status",
            "threat": False, "mode": current_mode
        }
    if API_KEY:
        resp = call_gemini(cmd, use_history=True)
        last_ai_reply = f"{resp['main']} - {resp['sub']}"
        return publish_event(resp)
    if any(w in low for w in ["oi", "ola", "olá", "iniciar"]):
        return publish_event({"main": "QUAIS SAO OS SEUS COMANDOS?", "sub": "Sistema V3.5 operacional.", "threat": False, "mode": current_mode})
    return {"main": "MODO OFFLINE ATIVO.", "sub": "Envie 'key SUA_CHAVE' no Termux para IA real ou 'ajuda' para comandos.", "threat": False, "mode": current_mode}
ICON_SVG = '''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
  <rect width="512" height="512" fill="#f6f6f6"/>
  <rect x="36" y="36" width="440" height="440" fill="none" stroke="#111111" stroke-width="14"/>
  <polygon points="256,120 392,370 120,370" fill="#e60000"/>
</svg>'''
MANIFEST_JSON = json.dumps({
    "name": "SAMARITANO V3.5",
    "short_name": "SAMARITANO",
    "start_url": "/",
    "display": "standalone",
    "background_color": "#f6f6f6",
    "theme_color": "#f6f6f6",
    "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}]
})
HTML_PAGE = r'''<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
  <meta name="theme-color" content="#f6f6f6">
  <meta name="mobile-web-app-capable" content="yes">
  <link rel="manifest" href="/manifest.json">
  <link rel="icon" type="image/svg+xml" href="/icon.svg">
  <title>SAMARITAN // V3.5</title>
  <style>
    :root { --bg: #070b10; --fg: #e6f1ff; --muted: #8aa0b8; --accent: #ff2a55; --line: rgba(0,229,255,0.22); --pill-bg: rgba(13,20,30,0.88); }
    body.machine-mode { --bg: #050b14; --fg: #e8f1ff; --muted: #7e9bbd; --accent: #f5c518; --line: rgba(245,197,24,0.25); --pill-bg: rgba(255,255,255,0.07); }
    body.war-mode { --bg: #120608; --fg: #ffffff; --muted: #cccccc; --accent: #ff2a2a; --line: rgba(255,42,42,0.45); --pill-bg: rgba(255,255,255,0.08); }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body { background: var(--bg); color: var(--fg); font-family: 'Segoe UI', Helvetica, Arial, sans-serif; height: 100vh; overflow: hidden; display: flex; flex-direction: column; justify-content: space-between; position: relative; transition: background 0.35s ease, color 0.35s ease; }
    body::before { content: ""; position: absolute; inset: 0; background-image: linear-gradient(to right, var(--line) 1px, transparent 1px), linear-gradient(to bottom, var(--line) 1px, transparent 1px); background-size: 38px 38px; opacity: 0.35; pointer-events: none; }
    .hud-bar { display: flex; justify-content: space-between; padding: 12px 18px; font-family: 'Courier New', monospace; font-size: 11px; letter-spacing: 1px; color: var(--muted); z-index: 2; flex-wrap: wrap; gap: 6px; }
    .dot { display: inline-block; width: 7px; height: 7px; background: var(--accent); border-radius: 50%; margin-right: 6px; animation: blink 1.3s infinite; }
    .stage { flex: 1; display: flex; flex-direction: column; justify-content: center; align-items: center; text-align: center; padding: 0 7%; z-index: 2; position: relative; }
    .crosshair { position: absolute; width: min(88vw, 480px); height: 165px; border-left: 1px solid var(--line); border-right: 1px solid var(--line); pointer-events: none; transition: all 0.3s ease; }
    .threat .crosshair { border-color: var(--accent); transform: scale(1.06); }
    #main-txt { font-size: clamp(1.15rem, 3.2vw, 2.1rem); font-weight: 700; letter-spacing: 0.16em; text-transform: uppercase; line-height: 1.35; min-height: 50px; display: flex; align-items: center; justify-content: center; }
    .threat #main-txt { color: var(--accent); }
    #sub-txt { margin-top: 12px; font-family: 'Courier New', monospace; font-size: clamp(11px, 1.9vw, 13px); letter-spacing: 1px; color: var(--muted); max-width: 740px; line-height: 1.5; max-height: 27vh; overflow-y: auto; white-space: pre-line; }
    .icon-box { margin-top: 20px; height: 24px; display: flex; align-items: center; justify-content: center; }
    .tri { width: 22px; height: 20px; animation: pulse 1.3s infinite ease-in-out; }
    .threat .tri { animation: pulse-fast 0.4s infinite ease-in-out; }
    .machine-box { display: none; width: 20px; height: 20px; border: 2.5px solid var(--accent); animation: pulse 1.1s infinite ease-in-out; }
    body.machine-mode .tri { display: none; }
    body.machine-mode .machine-box { display: block; }
    .controls-area { width: 94%; max-width: 680px; margin: 0 auto 8px auto; z-index: 3; display: flex; flex-direction: column; gap: 8px; }
    .quick-pills { display: flex; flex-wrap: wrap; justify-content: center; gap: 5px; }
    .pill { background: var(--pill-bg); color: var(--fg); border: 1px solid var(--line); padding: 5px 9px; font-family: 'Courier New', monospace; font-size: 10px; letter-spacing: 0.8px; cursor: pointer; }
    .pill:hover, .pill.active { border-color: var(--accent); color: var(--accent); }
    .input-row { display: flex; align-items: center; border-bottom: 1.5px solid var(--muted); padding-bottom: 6px; }
    .input-row:focus-within { border-bottom-color: var(--accent); }
    .arrow { color: var(--accent); margin-right: 10px; font-weight: bold; }
    #cmd-input { flex: 1; background: transparent; border: none; outline: none; font-family: 'Courier New', monospace; font-size: 14px; letter-spacing: 1px; color: var(--fg); }
    .btn-send { background: transparent; color: var(--fg); border: 1px solid var(--line); padding: 5px 12px; font-family: 'Courier New', monospace; font-size: 11px; cursor: pointer; }
    .btn-send:active { background: var(--accent); color: #fff; }
    #graph-overlay { display: none; position: fixed; inset: 0; background: var(--bg); z-index: 20; flex-direction: column; justify-content: space-between; padding: 16px; }
    #graph-overlay.open { display: flex; }
    .graph-head { display: flex; justify-content: space-between; align-items: center; font-family: 'Courier New', monospace; font-size: 12px; letter-spacing: 1.5px; border-bottom: 1px solid var(--line); padding-bottom: 8px; }
    #net-canvas { flex: 1; width: 100%; height: 100%; cursor: pointer; }
    #graph-info { font-family: 'Courier New', monospace; font-size: 12px; padding: 10px; border-top: 1px solid var(--line); color: var(--muted); min-height: 48px; }
    @keyframes pulse { 0%, 100% { opacity: 1; transform: scale(1); } 50% { opacity: 0.25; transform: scale(0.88); } }
    @keyframes pulse-fast { 0%, 100% { opacity: 1; transform: scale(1.15); } 50% { opacity: 0.15; transform: scale(0.85); } }
    @keyframes blink { 0%, 100% { opacity: 1; } 50% { opacity: 0.2; } }
  </style>



</head>
<body>
  <header class="hud-bar">
    <div id="sys-title"><span class="dot"></span>SAMARITAN // V3.5</div>
    <div id="tel-top">BAT: -- | TEMP: -- | 00:00:00 UTC</div>
  </header>
  <main class="stage" id="stage">
    <div class="crosshair"></div>
    <div id="main-txt">SINCRONIZANDO...</div>
    <div id="sub-txt">CONECTADO AO NUCLEO COMPARTILHADO</div>
    <div class="icon-box">
      <svg class="tri" viewBox="0 0 24 22"><polygon points="12,2 22,20 2,20" fill="#e60000"/></svg>
      <div class="machine-box"></div>
    </div>
  </main>
  <section class="controls-area">
    <div class="quick-pills">
      <button class="pill" id="btn-mic" onclick="startVoice()">VOZ</button>
      <button class="pill" id="btn-tts" onclick="toggleTTS()">FALA: OFF</button>
      <button class="pill" onclick="quickSend('diretriz global')">DIRETRIZ GLOBAL</button>
      <button class="pill" onclick="quickSend('boletim')">BOLETIM</button>
      <button class="pill" onclick="openGraph()">REDE / GRAFO</button>
      <button class="pill" onclick="quickSend('numero')">NUMERO</button>
      <button class="pill" onclick="quickSend('guerra')">GUERRA IA</button>
      <button class="pill" onclick="toggleSysMode()">ALTERNAR IA</button>
      <button class="pill" onclick="sendQuick('dossies')">DOSSIES</button>
      <button class="pill" onclick="sendQuick('relatorio')">RELATORIO</button>
      <button class="pill" onclick="sendQuick('limpar msgs')">LIMPAR MSGS</button>
      <button class="pill" onclick="sendQuick('ajuda')">AJUDA</button>
      <button class="pill" onclick="sendQuick('status')">STATUS</button>
      <button class="pill" onclick="prepExec()">EXEC</button>
      <button class="pill" onclick="sendQuick('alerta')">ALERTA</button>
    </div>
    <div class="input-row">
      <span class="arrow">&#9650;</span>
      <input type="text" id="cmd-input" placeholder="INSIRA SEU COMANDO..." autocomplete="off">
      <button class="btn-send" onclick="sendCmd()">ENVIAR</button>
    </div>
  </section>
  <footer class="hud-bar">
    <div id="tel-wifi">REDE: SINCRONIZADA</div>
    <div id="tel-vig">MULTI-TERMINAL: ON</div>
  </footer>
  <div id="graph-overlay">
    <div class="graph-head">
      <span>MAPA TATICO DE CONEXOES // DOSSIES</span>
      <button class="pill" onclick="closeGraph()">FECHAR [X]</button>
    </div>
    <canvas id="net-canvas"></canvas>
    <div id="graph-info">Toque em qualquer no para inspecionar os dados do ativo.</div>
  </div>
  <script>
    const mainTxt = document.getElementById('main-txt');
    const subTxt = document.getElementById('sub-txt');
    const stage = document.getElementById('stage');
    const input = document.getElementById('cmd-input');
    function sendQuick(c) { input.value = c; const btn = document.querySelector('#cmd-bar button, #send-btn'); if (btn) btn.click(); else input.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter'})); }
    const sysTitle = document.getElementById('sys-title');
    let audioCtx = null, ttsEnabled = false, activeSys = 'SAMARITANO', graphAnim = null, graphNodes = [], lastSeq = 0;
    function beep(freq = 1200, dur = 0.025) {
      try {
        if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
        if (audioCtx.state === 'suspended') audioCtx.resume();
        const o = audioCtx.createOscillator(), g = audioCtx.createGain();
        o.frequency.value = freq;
        g.gain.setValueAtTime(0.03, audioCtx.currentTime);
        g.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + dur);
        o.connect(g); g.connect(audioCtx.destination);
        o.start(); o.stop(audioCtx.currentTime + dur);
      } catch (e) {}
    }
    function speakText(text) {
      if (!ttsEnabled || !('speechSynthesis' in window)) return;
      window.speechSynthesis.cancel();
      const u = new SpeechSynthesisUtterance(text);
      u.lang = 'pt-BR'; u.rate = 1.05; u.pitch = activeSys === 'MAQUINA' ? 1.0 : 0.75;
      window.speechSynthesis.speak(u);
    }
    function toggleTTS() {
      ttsEnabled = !ttsEnabled;
      const btn = document.getElementById('btn-tts');
      btn.textContent = ttsEnabled ? 'FALA: ON' : 'FALA: OFF';
      btn.classList.toggle('active', ttsEnabled);
      if (!ttsEnabled && 'speechSynthesis' in window) window.speechSynthesis.cancel();
    }
    function startVoice() {
      const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SR) { subTxt.textContent = 'Voz exige acesso via localhost ou HTTPS.'; return; }
      const btn = document.getElementById('btn-mic'), rec = new SR();
      rec.lang = 'pt-BR'; rec.interimResults = false;
      btn.classList.add('active'); btn.textContent = 'OUVINDO...';
      rec.onresult = (e) => { input.value = e.results[0][0].transcript; sendCmd(); };
      rec.onerror = () => { subTxt.textContent = 'Falha no microfone. Verifique permissao.'; };
      rec.onend = () => { btn.classList.remove('active'); btn.textContent = 'VOZ'; };
      rec.start();
    }
    function applyMode(mode) {
      document.body.classList.remove('machine-mode', 'war-mode');
      if (mode === 'MAQUINA') { activeSys = 'MAQUINA'; document.body.classList.add('machine-mode'); sysTitle.innerHTML = '<span class="dot"></span>THE MACHINE // ADMIN'; }
      else if (mode === 'WAR') { document.body.classList.add('war-mode'); sysTitle.innerHTML = '<span class="dot"></span>GUERRA DE SISTEMAS'; }
      else { activeSys = 'SAMARITANO'; sysTitle.innerHTML = '<span class="dot"></span>SAMARITAN // V3.5'; }
    }
    function toggleSysMode() { quickSend(activeSys === 'SAMARITANO' ? 'modo maquina' : 'modo samaritano'); }
    async function renderResponse(main, sub, threat, mode) {
      applyMode(mode);
      if (threat) { stage.classList.add('threat'); beep(420, 0.14); } else { stage.classList.remove('threat'); }
      mainTxt.textContent = ''; subTxt.textContent = sub || '';
      speakText(main + '. ' + (sub || ''));
      const words = (main || '').split(' '); let buf = '';
      for (let i = 0; i < words.length; i++) {
        buf += (i ? ' ' : '') + words[i]; mainTxt.textContent = buf;
        beep(threat ? 680 : (mode === 'MAQUINA' ? 950 : 1280), 0.025);
        await new Promise(r => setTimeout(r, 110));
      }
    }
    function quickSend(txt) { input.value = txt; sendCmd(); }
    async function sendCmd() {
      const val = input.value.trim(); if (!val) return;
      input.value = ''; mainTxt.textContent = 'PROCESSANDO...'; subTxt.textContent = 'ACESSANDO NUCLEO E REDES EXTERNAS';
      stage.classList.remove('threat');
      try {
        const res = await fetch('/api/command', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({text: val, auth_pin: localStorage.getItem('sam_pin') || ''})
        });
        const data = await res.json();
        if (data.auth_ok) localStorage.setItem('sam_pin', val.split(' ').slice(1).join(' ').trim());
        if (data.seq) lastSeq = data.seq;
        await renderResponse(data.main, data.sub, data.threat, data.mode);
      } catch (e) { await renderResponse('ERRO DE COMUNICACAO.', 'Verifique o Termux.', true, activeSys); }
    }
    input.addEventListener('keydown', e => { if (e.key === 'Enter') sendCmd(); });
    async function syncState() {
      try {
        const res = await fetch('/api/state');
        const ev = await res.json();
        if (ev.seq && ev.seq !== lastSeq) {
          lastSeq = ev.seq;
          await renderResponse(ev.main, ev.sub, ev.threat, ev.mode);
        }
      } catch (e) {}
    }
    setInterval(syncState, 2000);
    syncState();
    async function refreshTelemetry() {
      try {
        const res = await fetch('/api/telemetry'); const t = await res.json();
        const utc = new Date().toISOString().split('T')[1].slice(0, 8) + ' UTC';
        document.getElementById('tel-top').textContent = `BAT: ${t.battery} | TEMP: ${t.temp} | ${utc}`;
        document.getElementById('tel-wifi').textContent = `REDE: ${t.wifi}`;
        document.getElementById('tel-vig').textContent = `VIGILIA: ${t.vigilia ? 'ON' : 'OFF'} | MULTI-TERMINAL: ON`;
      } catch (e) {}
    }
    setInterval(refreshTelemetry, 5000); refreshTelemetry();
    async function openGraph() {
      document.getElementById('graph-overlay').classList.add('open');
      const canvas = document.getElementById('net-canvas');
      canvas.width = canvas.clientWidth; canvas.height = canvas.clientHeight;
      let dossiers = [];
      try { const r = await fetch('/api/dossiers'); dossiers = await r.json(); } catch (e) {}
      const cx = canvas.width / 2, cy = canvas.height / 2, rad = Math.min(cx, cy) * 0.62;
      graphNodes = [{ x: cx, y: cy, label: activeSys, info: 'NUCLEO CENTRAL DE VIGILANCIA', center: true }];
      if (dossiers.length === 0) {
        graphNodes.push({ x: cx + rad, y: cy, label: 'SEM DOSSIES', info: 'Use: dossie criar NOME | NOTAS', center: false });
      } else {
        dossiers.forEach((d, idx) => {
          const ang = (idx / dossiers.length) * Math.PI * 2 - Math.PI / 2;
          graphNodes.push({ x: cx + Math.cos(ang) * rad, y: cy + Math.sin(ang) * rad, label: d.codename, info: `[${d.status}] ${d.notes}`, center: false });
        });
      }
      const ctx = canvas.getContext('2d'); let t = 0;
      function draw() {
        t += 0.03; ctx.clearRect(0, 0, canvas.width, canvas.height);
        const cs = getComputedStyle(document.body);
        const fg = cs.getPropertyValue('--fg').trim(), acc = cs.getPropertyValue('--accent').trim(), muted = cs.getPropertyValue('--muted').trim();
        const hub = graphNodes[0];
        for (let i = 1; i < graphNodes.length; i++) {
          const n = graphNodes[i];
          ctx.beginPath(); ctx.setLineDash([5, 5]); ctx.lineDashOffset = -t * 18;
          ctx.strokeStyle = muted; ctx.lineWidth = 1.2; ctx.moveTo(hub.x, hub.y); ctx.lineTo(n.x, n.y); ctx.stroke();
        }
        ctx.setLineDash([]);
        graphNodes.forEach((n, idx) => {
          const pulse = n.center ? 14 + Math.sin(t * 2) * 3 : 9 + Math.sin(t * 2 + idx) * 2;
          ctx.beginPath(); ctx.arc(n.x, n.y, pulse, 0, Math.PI * 2); ctx.fillStyle = n.center ? acc : fg; ctx.fill();
          ctx.font = 'bold 11px Courier New'; ctx.fillStyle = fg; ctx.textAlign = 'center';
          ctx.fillText(n.label, n.x, n.y + pulse + 16);
        });
        graphAnim = requestAnimationFrame(draw);
      }
      if (graphAnim) cancelAnimationFrame(graphAnim); draw();
    }
    document.getElementById('net-canvas').addEventListener('click', (e) => {
      const rect = e.target.getBoundingClientRect(), x = e.clientX - rect.left, y = e.clientY - rect.top;
      for (const n of graphNodes) {
        if (Math.hypot(n.x - x, n.y - y) < 28) { document.getElementById('graph-info').textContent = `${n.label}: ${n.info}`; beep(1300, 0.03); break; }
      }
    });
    function closeGraph() { document.getElementById('graph-overlay').classList.remove('open'); if (graphAnim) cancelAnimationFrame(graphAnim); }
  </script>







<style id="samaritano-mobile-layout">
  :root {
    --bg: #050911;
    --panel: rgba(10, 18, 30, 0.92);
    --panel-hover: rgba(18, 32, 52, 0.98);
    --border: rgba(0, 229, 255, 0.25);
    --border-hi: rgba(0, 229, 255, 0.72);
    --text: #f4f9ff;
    --soft: #dcebff;
    --cyan: #00e5ff;
    --red: #ff2a55;
  }

  * {
    box-sizing: border-box;
  }

  html, body {
    margin: 0;
    padding: 0;
    min-height: 100dvh;
    width: 100%;
    overflow-x: hidden;
    background-color: var(--bg) !important;
    background-image:
      radial-gradient(circle at 50% 22%, rgba(0, 229, 255, 0.08), transparent 58%),
      linear-gradient(to right, rgba(0, 229, 255, 0.05) 1px, transparent 1px),
      linear-gradient(to bottom, rgba(0, 229, 255, 0.05) 1px, transparent 1px) !important;
    background-size: 100% 100%, 26px 26px, 26px 26px !important;
    color: var(--text) !important;
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace !important;
  }

  body.alert-pulse {
    box-shadow: inset 0 0 0 2px rgba(255, 42, 85, 0.6), inset 0 0 36px rgba(255, 42, 85, 0.22) !important;
  }

  /* Garante brilho alto nos textos secundários sem estourar o layout */
  .hud-bar, .hud-bar *, #tel-top, .sub, .sub-msg, .muted, small {
    color: var(--soft) !important;
    opacity: 1 !important;
  }

  /* Feed compacto e alinhado dentro do palco */
  #sam-feed {
    position: static !important;
    transform: none !important;
    width: min(92vw, 520px);
    max-height: 72px;
    overflow-y: auto;
    margin: 10px auto;
    padding: 7px 10px;
    border-radius: 10px;
    background: rgba(7, 13, 22, 0.92);
    border: 1px solid var(--border);
    font-size: 11px;
    line-height: 1.35;
    color: var(--soft);
  }

  .sam-feed-item {
    padding: 3px 0;
    border-bottom: 1px solid rgba(255, 255, 255, 0.06);
    word-break: break-word;
  }

  .sam-feed-item:last-child {
    border-bottom: none;
  }

  .sam-feed-threat {
    color: #ff7a93 !important;
  }

  /* Toast discreto */
  #sam-toast {
    position: fixed;
    top: 46px;
    right: 10px;
    max-width: 78vw;
    padding: 7px 11px;
    border-radius: 8px;
    background: rgba(8, 16, 28, 0.96);
    border: 1px solid var(--border-hi);
    color: var(--cyan);
    font-size: 11px;
    z-index: 9999;
    opacity: 0;
    pointer-events: none;
    transition: opacity 0.2s ease;
  }

  #sam-toast.show {
    opacity: 1;
  }

  /* Alinha APENAS os botões .pill em grade limpa sem afetar barra de comando */
  .pill {
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    min-height: 34px !important;
    height: 34px !important;
    padding: 4px 8px !important;
    margin: 3px !important;
    border-radius: 8px !important;
    background: var(--panel) !important;
    border: 1px solid var(--border) !important;
    color: var(--text) !important;
    font-size: 10px !important;
    font-weight: 600 !important;
    letter-spacing: 0.04em !important;
    text-transform: uppercase !important;
    white-space: nowrap !important;
    cursor: pointer;
    transition: border-color 0.15s ease, background 0.15s ease;
  }

  .pill:hover, .pill:active {
    background: var(--panel-hover) !important;
    border-color: var(--border-hi) !important;
    color: var(--cyan) !important;
  }

  @media (max-width: 600px) {
    .pill {
      flex: 1 1 calc(25% - 6px);
      min-width: 68px;
      font-size: 9.5px !important;
      padding: 4px 4px !important;
    }
  }
</style>
<div id="sam-toast"></div>
<script id="samaritano-hud-script">
  (function() {
    function showToast(msg) {
      const t = document.getElementById('sam-toast');
      if (!t) return;
      t.textContent = msg;
      t.classList.add('show');
      clearTimeout(window.__samToastTimer);
      window.__samToastTimer = setTimeout(() => t.classList.remove('show'), 2200);
    }

    window.prepExec = function() {
      const inp = document.querySelector('input[type="text"], input:not([type]), #cmd-input');
      if (!inp) return;
      inp.value = 'exec ';
      inp.focus();
      showToast('Digite o comando apos exec');
    };

    function ensureFeed() {
      let feed = document.getElementById('sam-feed');
      if (feed) return feed;
      feed = document.createElement('div');
      feed.id = 'sam-feed';
      const stage = document.getElementById('stage');
      if (stage) {
        stage.appendChild(feed);
      } else {
        document.body.appendChild(feed);
      }
      return feed;
    }

    function pushFeed(text, isThreat) {
      if (!text) return;
      const feed = ensureFeed();
      const el = document.createElement('div');
      el.className = 'sam-feed-item' + (isThreat ? ' sam-feed-threat' : '');
      const now = new Date().toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', second: '2-digit'});
      el.textContent = '[' + now + '] ' + text;
      feed.prepend(el);
      while (feed.children.length > 8) {
        feed.removeChild(feed.lastChild);
      }
    }

    async function refreshTelemetry() {
      try {
        const res = await fetch('/api/state', {cache: 'no-store'});
        if (!res.ok) return;
        const data = await res.json();
        const tel = document.getElementById('tel-top');
        if (tel && (data.bat || data.temp)) {
          const parts = tel.textContent.split('|');
          const utcPart = parts.length >= 3 ? parts[2].trim() : new Date().toISOString().substr(11, 8) + ' UTC';
          tel.textContent = `BAT: ${data.bat || (f'{_read_sys_power_supply()[0]}%' if _read_sys_power_supply()[0] is not None else (f'{_read_sys_power_supply()[1]}C' if _read_sys_power_supply()[1] is not None else 'N/D'))} | TEMP: ${data.temp || 'N/D'} | ${utcPart}`;
        }
      } catch (e) {}
    }

    const origRender = window.renderResponse;
    if (typeof origRender === 'function' && !window.__samWrapped) {
      window.__samWrapped = true;
      window.renderResponse = async function(main, sub, threat, mode) {
        document.body.classList.toggle('alert-pulse', Boolean(threat));
        pushFeed((main || '') + (sub ? ' — ' + sub : ''), Boolean(threat));
        if (main) showToast(String(main).slice(0, 60));
        return await origRender.apply(this, arguments);
      };
    }

    setInterval(refreshTelemetry, 10000);
    setTimeout(refreshTelemetry, 800);
  })();
</script>

<style id="samaritano-suite-ui">
  #sam-graph-box {
    display: none;
    width: min(92vw, 520px);
    margin: 10px auto;
    padding: 10px;
    border-radius: 10px;
    background: rgba(7, 14, 24, 0.94);
    border: 1px solid rgba(0, 229, 255, 0.35);
  }
  #sam-graph-box.active {
    display: block;
  }
  .sam-graph-grid {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 8px;
    margin-top: 8px;
  }
  .sam-node {
    padding: 8px 6px;
    border-radius: 8px;
    background: rgba(14, 26, 44, 0.95);
    border: 1px solid rgba(0, 229, 255, 0.28);
    color: #e8f6ff;
    font-size: 10px;
    text-align: center;
    white-space: pre-line;
  }
  .sam-node.threat {
    border-color: #ff2a55;
    color: #ff8ca1;
  }
  .sam-graph-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 10px;
    color: #00e5ff;
  }
</style>
<script id="samaritano-suite-script">
  (function() {
    function ensureGraphBox() {
      let box = document.getElementById('sam-graph-box');
      if (box) return box;
      box = document.createElement('div');
      box.id = 'sam-graph-box';
      box.innerHTML = '<div class="sam-graph-head"><span>MAPA DE NOS // REDE E DOSSIES</span><button class="pill" style="height:24px;min-height:24px;padding:0 8px;font-size:9px;" onclick="document.getElementById(\'sam-graph-box\').classList.remove(\'active\')">FECHAR</button></div><div class="sam-graph-grid" id="sam-graph-grid"></div>';
      const feed = document.getElementById('sam-feed');
      if (feed && feed.parentElement) {
        feed.parentElement.insertBefore(box, feed);
      } else {
        document.body.appendChild(box);
      }
      return box;
    }

    window.renderSamGraph = function(nodes) {
      const box = ensureGraphBox();
      const grid = document.getElementById('sam-graph-grid');
      if (!grid) return;
      const list = Array.isArray(nodes) && nodes.length ? nodes : [
        {label: 'HUD\n:8080', threat: false},
        {label: 'SQLITE\nDB', threat: false},
        {label: 'GEMINI\nAI', threat: false}
      ];
      grid.innerHTML = '';
      list.forEach(n => {
        const el = document.createElement('div');
        el.className = 'sam-node' + (n.threat ? ' threat' : '');
        el.textContent = n.label || n.id || 'NO';
        grid.appendChild(el);
      });
      box.classList.add('active');
    };

    const prevRender = window.renderResponse;
    if (typeof prevRender === 'function' && !window.__samSuiteWrapped) {
      window.__samSuiteWrapped = true;
      window.renderResponse = async function(main, sub, threat, mode) {
        const txt = String(main || '').toLowerCase();
        if (txt.includes('grafo')) {
          window.renderSamGraph();
        }
        return await prevRender.apply(this, arguments);
      };
    }
  })();
</script>

<style id="samaritano-hide-leaked-footer">
  body > div:last-of-type:not(#stage):not(#sam-toast):not(#sam-graph-box),
  footer {
    max-width: 100%;
    overflow-x: hidden;
  }
</style>
<script id="samaritano-hide-leaked-footer-js">
  (function() {
    document.querySelectorAll('body *').forEach(el => {
      if (el.children.length === 0) {
        const t = (el.textContent || '').trim();
        if (t.startsWith('REDE:') || (t.includes('VIGILIA:') && t.includes('MULTI-TERMINAL:'))) {
          el.style.display = 'none';
        }
      }
    });
  })();
</script>
<script id="samaritano-footer-purge">
  (function() {
    function purgeFooter() {
      document.querySelectorAll('body *').forEach(el => {
        if (el.id === 'sam-feed' || el.id === 'sam-toast' || el.id === 'sam-graph-box') return;
        const txt = (el.textContent || '').trim();
        if (
          el.children.length === 0 &&
          (txt.startsWith('REDE:') || txt.startsWith('VIGILIA:') || txt.includes('MULTI-TERMINAL:'))
        ) {
          el.remove();
        }
      });
    }
    purgeFooter();
    setTimeout(purgeFooter, 400);
    setInterval(purgeFooter, 3000);
  })();
</script>
</body>
</html>'''
class SamaritanHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass
    def do_GET(self):
        if self.path == "/" or self.path == "/index.html":
            body = HTML_PAGE.encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        elif self.path == "/manifest.json":
            body = MANIFEST_JSON.encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "application/manifest+json; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        elif self.path == "/icon.svg":
            body = ICON_SVG.encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "image/svg+xml; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        elif self.path == "/api/state":
            with state_lock:
                body = json.dumps(latest_event).encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "application/json; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        elif self.path == "/api/telemetry":
            with state_lock:
                body = json.dumps(telemetry).encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "application/json; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        elif self.path == "/api/dossiers":
            body = json.dumps([{"codename": c, "status": st, "notes": nt} for c, st, nt in db_list_dossiers()]).encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "application/json; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        else:
            self.send_response(404); self.end_headers()
    def do_POST(self):
        if self.path == "/api/command":
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length).decode("utf-8", errors="ignore")
            try:
                data = json.loads(raw)
                user_text = data.get("text", "").strip()
                auth_pin = data.get("auth_pin", "").strip()
            except Exception:
                user_text, auth_pin = "", ""
            req_pin = db_get_setting("web_pin", "")
            if not user_text:
                resp = {"main": "ENTRADA VAZIA.", "sub": "Nenhuma diretriz recebida.", "threat": False, "mode": current_mode}
            elif req_pin and user_text.lower().startswith("auth "):
                tried = user_text[5:].strip()
                if tried == req_pin:
                    resp = {"main": "ACESSO AUTORIZADO.", "sub": "Terminal web liberado.", "threat": False, "mode": current_mode, "auth_ok": True, "seq": latest_event["seq"]}
                else:
                    resp = {"main": "PIN INCORRETO.", "sub": "Acesso negado pelo sistema.", "threat": True, "mode": current_mode}
            elif req_pin and auth_pin != req_pin:
                resp = {"main": "TERMINAL PROTEGIDO.", "sub": "Digite: auth <PIN> para enviar comandos neste dispositivo.", "threat": True, "mode": current_mode}
            else:
                resp = process_input(user_text, from_web=True)
                with print_lock:
                    print(f"\n{GRAY}[WEB HUD] > {user_text}{RESET}")
                    col = RED if resp["threat"] else (YELLOW if resp.get("mode") == "MAQUINA" else WHITE)
                    print(f"{col}{BOLD}[{resp.get('mode', 'SAMARITANO')}] {resp['main']}{RESET}")
                    print(f"{GRAY}{resp['sub']}{RESET}")
                    sys.stdout.write(f"\n{RED}▲{RESET} COMANDO > "); sys.stdout.flush()
            out = json.dumps(resp).encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "application/json; charset=utf-8"); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
        else:
            self.send_response(404); self.end_headers()
def start_server():
    for port in range(8080, 8091):
        try:
            server = ThreadingHTTPServer(("0.0.0.0", port), SamaritanHandler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            return port
        except OSError:
            continue
    return None
def print_banner(port):
    os.system("clear")
    lan_ip = get_lan_ip()
    print(f"{RED}{BOLD}")
    print("          /\\")
    print("         /  \\")
    print("        / /\\ \\")
    print("       / ____ \\")
    print("      /_/    \\_\\")
    print(f"{RESET}")
    print(f"{BOLD}  SAMARITANO V3.5 // REDE MULTI-TERMINAL E DIRETRIZ GLOBAL{RESET}")
    print(f"{GRAY}  --------------------------------------------------------{RESET}")
    if port:
        print(f"  HUD CELULAR    : {WHITE}{BOLD}http://localhost:{port}{RESET}")
        print(f"  HUD P/ TODOS   : {CYAN}{BOLD}http://{lan_ip}:{port}{RESET} {GRAY}(Wi-Fi){RESET}")
    mode = f"{WHITE}GEMINI AUTO-FALLBACK (CONECTADO){RESET}" if API_KEY else f"{GRAY}OFFLINE (digite 'key SUA_CHAVE'){RESET}"
    print(f"  INTELIGENCIA   : {mode}")
    print(f"  NOVOS COMANDOS : diretriz global | broadcast <msg> | pin <cod>")
    print(f"{GRAY}  --------------------------------------------------------{RESET}\n")
def main():
    init_db()
    threading.Thread(target=background_telemetry_loop, daemon=True).start()
    port = start_server()
    print_banner(port)
    print(f"{WHITE}{BOLD}[SAMARITANO] QUAIS SAO OS SEUS COMANDOS?{RESET}\n")
    while True:
        try:
            with print_lock:
                prompt_col = YELLOW if current_mode == "MAQUINA" else RED
                sys.stdout.write(f"{prompt_col}▲{RESET} COMANDO > "); sys.stdout.flush()
            if not sys.stdin or not sys.stdin.isatty():
                time.sleep(1)
                continue
            user_input = sys.stdin.readline()
            if not user_input:
                break
            cmd = user_input.strip()
            if not cmd:
                continue
            low = cmd.lower()
            if low in ["sair", "exit", "quit"]:
                print(f"\n{RED}[SAMARITANO] INTERFACE ENCERRADA.{RESET}\n"); break
            if low == "abrir" and port:
                os.system(f"termux-open-url http://localhost:{port} 2>/dev/null || echo 'Abra http://localhost:{port}'")
                continue
            resp = process_input(cmd, from_web=False)
            with print_lock:
                col = RED if resp["threat"] else (YELLOW if resp.get("mode") == "MAQUINA" else WHITE)
                print(f"\n{col}{BOLD}▲ {resp['main']}{RESET}")
                print(f"{GRAY}  {resp['sub']}{RESET}\n")
        except KeyboardInterrupt:
            print(f"\n{RED}[SAMARITANO] SESSAO INTERROMPIDA.{RESET}\n"); break
if __name__ == "__main__":
    main()
