# ── Basis-Image ───────────────────────────────────────────────────────────────
# Wir verwenden das offizielle Python 3.12 Image in der "slim" Variante.
# "slim" enthält nur das Nötigste — kein Compiler, keine Dev-Tools.
# Das reduziert die Image-Grösse und die Angriffsfläche.
FROM python:3.12-slim

# ── GitHub MCP Server Binary herunterladen ────────────────────────────────────
# Wir laden den offiziellen github-mcp-server Binary direkt von GitHub Releases.
#
# Warum nicht vom offiziellen Docker Image kopieren?
# Das Image (ghcr.io/github/github-mcp-server) ist "distroless" — es enthält
# nur den Binary, keine Shell, kein Package Manager. Der Binary-Pfad ist
# nicht dokumentiert und ändert sich zwischen Releases.
# Download von GitHub Releases ist stabiler und expliziter.
#
# Was passiert hier Schritt für Schritt:
# 1. apt-get update     — Paketliste aktualisieren
# 2. apt-get install    — curl installieren (für den Download)
# 3. rm -rf /var/lib/apt/lists/*  — apt Cache löschen (Image klein halten)
# 4. curl -fsSL        — Binary als tar.gz herunterladen
#    -f = Fehler bei HTTP Fehlercode, -s = kein Fortschrittsbalken, -S = Fehler anzeigen, -L = Redirects folgen
# 5. tar -xz           — tar.gz entpacken
#    -x = extrahieren, -z = gzip, -C = Zielverzeichnis, github-mcp-server = nur diese Datei
# 6. chmod +x          — Binary ausführbar machen
RUN apt-get update && apt-get install -y curl && rm -rf /var/lib/apt/lists/* \
    && curl -fsSL \
       "https://github.com/github/github-mcp-server/releases/latest/download/github-mcp-server_Linux_x86_64.tar.gz" \
       | tar -xz -C /usr/local/bin/ github-mcp-server \
    && chmod +x /usr/local/bin/github-mcp-server

# ── Arbeitsverzeichnis setzen ─────────────────────────────────────────────────
# Alle nachfolgenden Befehle laufen in /app.
# Entspricht "cd /app" — wird angelegt falls es nicht existiert.
WORKDIR /app

# ── Python Abhängigkeiten installieren ───────────────────────────────────────
# Zuerst nur requirements.txt kopieren (nicht den ganzen Code).
# Docker cached jeden Schritt — solange requirements.txt unverändert bleibt,
# wird pip install nicht erneut ausgeführt. Das beschleunigt Builds erheblich 
# wenn nur Code-Änderungen gemacht werden.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# --no-cache-dir: pip Cache nicht speichern → Image kleiner

# ── Anwendungscode kopieren ───────────────────────────────────────────────────
# Erst jetzt den Code kopieren — nach pip install.
# Grund: Wenn sich nur Code ändert, muss Docker nur ab hier neu bauen.
# pip install (langsam) bleibt gecacht.
COPY app/ ./app/

# ── Port deklarieren ──────────────────────────────────────────────────────────
# Dokumentiert dass der Container auf Port 8080 lauscht.
# Hat keine technische Wirkung — ACA und Docker nutzen es als Hinweis.
# Muss mit MCP_PORT und dem ACA Ingress Target Port übereinstimmen.
EXPOSE 8080

# ── Startbefehl ───────────────────────────────────────────────────────────────
# Wird ausgeführt wenn der Container startet.
# "python -u" = unbuffered output — Logs erscheinen sofort in ACA Log Stream
# statt erst wenn der interne Buffer voll ist.
CMD ["python", "-u", "app/main.py"]
