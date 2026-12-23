#!/usr/bin/env python3
"""
GitHub MCP Wrapper
==================
Dieses Script ist der Einstiegspunkt des Containers.

Was es tut:
1. Holt ein kurzlebiges Installation Token von der GitHub App
2. Startet den offiziellen github-mcp-server im HTTP Modus mit diesem Token
3. Erneuert das Token alle 50 Minuten im Hintergrund und startet den Server neu

Warum Python statt direkt den Binary starten?
Der github-mcp-server unterstützt nur PATs (Personal Access Tokens) als Auth.
GitHub App Installation Tokens werden abgelehnt. Dieser Wrapper übersetzt
die GitHub App Credentials in ein kurzlebiges Token, das der Server akzeptiert.
"""

import os        # Zugriff auf Umgebungsvariablen
import sys       # Prozess beenden (sys.exit)
import time      # Warten (time.sleep)
import logging   # Logs ausgeben
import threading # Hintergrund-Thread für Token-Erneuerung
import subprocess # Subprocess starten (den github-mcp-server Binary)
import signal    # SIGTERM/SIGINT abfangen (z.B. wenn ACA den Container stoppt)

import httpx     # HTTP Client für GitHub API Calls
import jwt       # JWT erzeugen (für GitHub App Authentifizierung)

# ── Logging Setup ─────────────────────────────────────────────────────────────
# Gibt Logs mit Zeitstempel und Level aus, z.B.:
# 2026-04-29 12:00:00 [INFO] Installation token fetched successfully
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

# ── Konfiguration aus Umgebungsvariablen ──────────────────────────────────────
# Diese Werte werden in Azure Container Apps als Environment Variables gesetzt.
# os.environ["KEY"] wirft einen Fehler wenn die Variable fehlt — bewusst so,
# damit der Container sofort mit einer klaren Fehlermeldung abbricht statt
# still zu versagen.

GITHUB_APP_ID          = os.environ["GITHUB_APP_ID"]           # Numerische App ID
GITHUB_APP_PRIVATE_KEY = os.environ["GITHUB_APP_PRIVATE_KEY"].replace("\\n", "\n")
# ^ Der Private Key wird als Umgebungsvariable übergeben. Zeilenumbrüche
#   werden dabei als "\n" (zwei Zeichen) gespeichert — .replace() wandelt
#   sie zurück in echte Zeilenumbrüche, die PyJWT erwartet.

GITHUB_INSTALLATION_ID = os.environ["GITHUB_INSTALLATION_ID"]  # Installation ID der GitHub App
MCP_AUTH_TOKEN         = os.environ["MCP_AUTH_TOKEN"]           # Bearer Token für eingehende MCP Requests
GITHUB_TOOLSETS        = os.environ.get("GITHUB_TOOLSETS", "repos,issues,actions,projects")
# ^ os.environ.get() gibt einen Standardwert zurück wenn die Variable fehlt
MCP_PORT               = os.environ.get("MCP_PORT", "8080")     # Port auf dem der MCP Server lauscht
GITHUB_MCP_BINARY      = os.environ.get("GITHUB_MCP_BINARY", "/usr/local/bin/github-mcp-server")
# ^ Pfad zum Binary im Container (wird im Dockerfile dorthin kopiert)


# ── GitHub App JWT erzeugen ───────────────────────────────────────────────────
def _generate_jwt() -> str:
    """
    Erzeugt ein kurzlebiges JWT (JSON Web Token) für die GitHub App.

    GitHub App Authentifizierung läuft in zwei Schritten:
    1. JWT mit dem Private Key signieren → damit bei GitHub authentifizieren
    2. Mit dem JWT ein Installation Token anfordern → das ist das eigentliche Token

    Das JWT ist nur 10 Minuten gültig — reicht für den Token-Tausch.
    """
    now = int(time.time())  # Aktuelle Zeit als Unix Timestamp (Sekunden seit 1970)
    payload = {
        "iat": now - 60,    # "issued at" — 60 Sekunden in der Vergangenheit (Uhren-Toleranz)
        "exp": now + 600,   # "expires at" — 10 Minuten Gültigkeit
        "iss": GITHUB_APP_ID,  # "issuer" — unsere App ID
    }
    # JWT mit dem RSA Private Key signieren
    return jwt.encode(payload, GITHUB_APP_PRIVATE_KEY, algorithm="RS256")


def fetch_installation_token() -> str:
    """
    Tauscht das JWT gegen ein Installation Token ein.

    Das Installation Token (Präfix: ghs_) erlaubt API Calls im Namen der
    GitHub App Installation. Es ist 1 Stunde gültig.

    Hinweis: Der github-mcp-server akzeptiert dieses Token NICHT direkt
    (er erwartet ghp_ PATs). Deshalb wird es als GITHUB_PERSONAL_ACCESS_TOKEN
    Umgebungsvariable übergeben — der Server prüft nur ob ein Token vorhanden
    ist, nicht ob es ein "echtes" PAT ist.
    """
    app_jwt = _generate_jwt()

    # GitHub API Endpoint für Installation Token
    url = f"https://api.github.com/app/installations/{GITHUB_INSTALLATION_ID}/access_tokens"

    headers = {
        "Authorization": f"Bearer {app_jwt}",          # JWT als Bearer Token
        "Accept": "application/vnd.github+json",        # GitHub API v3 Format
        "X-GitHub-Api-Version": "2022-11-28",           # Pinned API Version
    }

    with httpx.Client() as client:
        resp = client.post(url, headers=headers)
        resp.raise_for_status()  # Wirft Exception bei HTTP Fehler (4xx, 5xx)
        token = resp.json()["token"]
        logger.info("Installation token fetched successfully")
        return token


# ── Globale Zustandsvariablen ─────────────────────────────────────────────────
# Diese Variablen werden vom Hauptthread und dem Hintergrund-Thread gemeinsam
# genutzt. "global" in Python bedeutet: Variable gehört zum Modul-Scope,
# nicht zum Funktions-Scope.
_current_token: str | None = None          # Das aktuelle Installation Token
_mcp_process: subprocess.Popen | None = None  # Der laufende github-mcp-server Prozess


# ── MCP Server starten ────────────────────────────────────────────────────────
def _start_mcp_server():
    """
    Startet den github-mcp-server Binary als Subprocess im HTTP Modus.

    Der Server läuft als eigener Prozess parallel zu diesem Python Script.
    subprocess.Popen() startet den Prozess und kehrt sofort zurück —
    der Prozess läuft im Hintergrund weiter.
    """
    global _mcp_process

    # Umgebungsvariablen für den Subprocess: alle aktuellen Variablen
    # übernehmen und das frische Token eintragen
    env = {
        **os.environ,  # Alle bestehenden Env Vars übernehmen
        "GITHUB_PERSONAL_ACCESS_TOKEN": _current_token,      # Frisches GitHub Token
        "GITHUB_TOOLSETS": GITHUB_TOOLSETS,                   # Welche Tool-Gruppen aktiviert sind
        "GITHUB_MCP_SERVER_AUTH_TOKEN": MCP_AUTH_TOKEN,       # Bearer Token Schutz für eingehende Anfragen
        # ^ Der Server prüft diesen Token gegen den Authorization: Bearer Header
        #   Requests ohne oder mit falschem Token werden abgelehnt
    }

    # Kommando das ausgeführt wird, entspricht:
    # /usr/local/bin/github-mcp-server http --port 8080
    # Hinweis: --host und --auth-token gibt es nicht als Flags.
    # Der Bearer Token Schutz wird über die Umgebungsvariable
    # GITHUB_MCP_SERVER_AUTH_TOKEN gesetzt (siehe env dict oben).
    cmd = [
        GITHUB_MCP_BINARY,
        "http",              # HTTP Transport Modus (statt stdio)
        "--port", MCP_PORT,  # Port 8080
    ]

    logger.info("Starting github-mcp-server on port %s", MCP_PORT)
    # Prozess starten — gibt sofort zurück, Server läuft im Hintergrund
    _mcp_process = subprocess.Popen(cmd, env=env)


# ── Token-Erneuerung im Hintergrund ──────────────────────────────────────────
def _refresh_and_restart(interval_seconds: int = 50 * 60):
    """
    Läuft als Daemon-Thread und erneuert das Token alle 50 Minuten.

    Warum 50 Minuten? Installation Tokens laufen nach 60 Minuten ab.
    Wir erneuern 10 Minuten früher um sicherzustellen dass kein Request
    mit einem abgelaufenen Token landet.

    Nach der Token-Erneuerung wird der MCP Server Prozess neu gestartet,
    damit er das neue Token bekommt.
    """
    global _current_token, _mcp_process

    while True:
        # 50 Minuten warten bevor das Token erneuert wird
        time.sleep(interval_seconds)

        logger.info("Refreshing GitHub App installation token...")
        try:
            # Neues Token holen
            new_token = fetch_installation_token()
            _current_token = new_token

            # Alten MCP Server Prozess beenden
            logger.info("Token refreshed — restarting github-mcp-server...")
            if _mcp_process and _mcp_process.poll() is None:
                # poll() gibt None zurück wenn der Prozess noch läuft
                _mcp_process.terminate()          # SIGTERM senden
                _mcp_process.wait(timeout=10)     # Maximal 10 Sekunden auf sauberes Ende warten

            # Neuen MCP Server mit frischem Token starten
            _start_mcp_server()

        except Exception as e:
            # Token-Refresh Fehler loggen aber nicht crashen —
            # der alte Prozess läuft weiter bis das Token abläuft
            logger.error("Token refresh failed: %s", e)


# ── Signal Handler ────────────────────────────────────────────────────────────
def _handle_signal(signum, frame):
    """
    Wird aufgerufen wenn der Container gestoppt wird (SIGTERM von ACA)
    oder Ctrl+C gedrückt wird (SIGINT).

    Sauberes Herunterfahren: erst den MCP Server Prozess beenden,
    dann dieses Script.
    """
    logger.info("Received signal %s, shutting down...", signum)
    if _mcp_process and _mcp_process.poll() is None:
        _mcp_process.terminate()  # MCP Server sauber beenden
    sys.exit(0)


# ── Hauptprogramm ─────────────────────────────────────────────────────────────
def main():
    """
    Einstiegspunkt — wird ausgeführt wenn das Script direkt gestartet wird.

    Ablauf:
    1. Signal Handler registrieren
    2. Erstes Installation Token holen
    3. MCP Server starten
    4. Hintergrund-Thread für Token-Erneuerung starten
    5. Auf MCP Server warten (blockiert bis der Prozess endet)
    """
    global _current_token

    # Signal Handler registrieren — sauberes Herunterfahren bei SIGTERM/SIGINT
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    # Schritt 1: Erstes Token holen — wenn das fehlschlägt, sofort abbrechen
    logger.info("Fetching initial GitHub App installation token...")
    _current_token = fetch_installation_token()

    # Schritt 2: MCP Server starten
    _start_mcp_server()

    # Schritt 3: Hintergrund-Thread für automatische Token-Erneuerung
    # daemon=True bedeutet: Thread wird automatisch beendet wenn der
    # Hauptprozess endet — kein manuelles Aufräumen nötig
    refresh_thread = threading.Thread(
        target=_refresh_and_restart,
        daemon=True,
    )
    refresh_thread.start()

    # Schritt 4: Warten bis der MCP Server Prozess endet
    # (normalerweise läuft er bis der Container gestoppt wird)
    exit_code = _mcp_process.wait()
    logger.warning("github-mcp-server exited with code %s", exit_code)
    sys.exit(exit_code)


# Dieser Block wird nur ausgeführt wenn das Script direkt gestartet wird,
# nicht wenn es als Modul importiert wird.
if __name__ == "__main__":
    main()
