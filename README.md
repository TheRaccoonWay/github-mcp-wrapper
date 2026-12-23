# github-mcp-wrapper

Anleitung mit allen Schritten: [GitHub MCP Server für Copilot Studio selbst hosten](https://the-raccoon-way.de/posts/github-mcp-server/)

HTTP Wrapper um den offiziellen `ghcr.io/github/github-mcp-server` Binary.

Ermöglicht Copilot Studio und anderen MCP Clients die Verbindung via HTTPS,
mit automatischer Token-Erneuerung über GitHub App Credentials.

---

## Architektur

```
MCP Client (Copilot Studio, Claude Desktop, VS Code, ...)
    ↓ HTTPS POST /mcp  (Authorization: Bearer <Fine-Grained PAT>)
github-mcp-wrapper (Azure Container Apps)
    ↓ GitHub App JWT → Installation Token (automatisch erneuert alle 50 Min.)
github-mcp-server Binary (HTTP Modus, Port 8080)
    ↓ GitHub API
GitHub
```

---

## Wichtiges Learning: Authentifizierung

> ⚠️ Der `github-mcp-server` akzeptiert im HTTP Modus **nur gültige GitHub Tokens**
> (`ghp_...` oder `github_pat_...`) im Authorization Header.
> Eigene zufällige Bearer Tokens werden mit `bad request: Authorization header is badly formatted` abgelehnt.

### Konsequenzen

- `GITHUB_MCP_SERVER_AUTH_TOKEN` muss ein echter **Fine-Grained PAT** sein
- Dieser PAT dient gleichzeitig als **Endpoint-Schutz** (Türsteher) UND als **GitHub API Fallback-Token**
- `GITHUB_PERSONAL_ACCESS_TOKEN` sollte denselben PAT enthalten (Fallback wenn kein Authorization Header mitgeschickt wird)
- MCP Clients müssen den PAT als `Authorization: Bearer github_pat_...` Header mitschicken

### Warum trotzdem GitHub App?

Der Wrapper mit GitHub App Auth stellt sicher dass:
- Keine langlebigen Tokens direkt in ACA Umgebungsvariablen gespeichert werden müssen
- Der Wrapper automatisch kurzlebige Installation Tokens (60 Min.) generiert
- Bei Token-Ablauf keine manuelle Rotation nötig ist

Der Fine-Grained PAT wird weiterhin für den Endpoint-Schutz benötigt —
er kann aber mit eingeschränkten Scopes erstellt werden.

---

## Umgebungsvariablen

| Variable | Beschreibung |
|---|---|
| `GITHUB_APP_ID` | GitHub App ID (Zahl) |
| `GITHUB_APP_PRIVATE_KEY` | RSA Private Key (PEM, Zeilenumbrüche als echte `\n`) |
| `GITHUB_INSTALLATION_ID` | App Installation ID |
| `GITHUB_MCP_SERVER_AUTH_TOKEN` | Fine-Grained PAT — Endpoint-Schutz UND API Fallback-Token |
| `MCP_AUTH_TOKEN` | Gleicher Fine-Grained PAT, vom Wrapper zwingend benötigt |
| `GITHUB_PERSONAL_ACCESS_TOKEN` | Gleicher Fine-Grained PAT wie oben (Fallback ohne Header) |
| `GITHUB_TOOLSETS` | Komma-getrennte Toolsets (Standard: `repos,issues,actions,projects`) |
| `MCP_PORT` | Port des MCP Servers (Standard: `8080`) |

### Permissions des Fine-Grained PAT

**Resource owner:** eure GitHub-Organisation  
**Repository access:** All repositories

| Bereich | Permission | Level |
|---|---|---|
| Repository | Contents | Read |
| Repository | Issues | Read & Write |
| Repository | Actions | Read |
| Repository | Metadata | Read |
| Organization | Projects | Read & Write |

---

## Endpoint

- `POST /mcp` — MCP JSON-RPC Endpoint
  - Header: `Authorization: Bearer <Fine-Grained PAT>`
  - Content-Type: `application/json`

### Beispiel curl

```bash
curl -X POST https://<deine-aca-url>/mcp \
  -H 'Authorization: Bearer github_pat_...' \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","method":"tools/list","params":{},"id":1}'
```

---

## Lokale Entwicklung

```bash
export GITHUB_APP_ID=123456
export GITHUB_APP_PRIVATE_KEY="$(cat private-key.pem)"
export GITHUB_INSTALLATION_ID=78901234
export MCP_AUTH_TOKEN=github_pat_...
export GITHUB_MCP_SERVER_AUTH_TOKEN=github_pat_...
export GITHUB_PERSONAL_ACCESS_TOKEN=github_pat_...

pip install -r requirements.txt
python app/main.py
```

---

## CI/CD

GitHub Actions baut das Docker Image und pusht es nach GHCR:

```
ghcr.io/<username>/github-mcp-wrapper:latest
```

ACA zieht das Image direkt von GHCR — kein Deploy-Schritt in GitHub Actions nötig.
Nach einem neuen Build einfach eine neue Revision in Azure Container Apps erstellen.

### Registry Credentials in ACA

| Feld | Wert |
|---|---|
| Registry login server | `ghcr.io` |
| Username | euer GitHub Username |
| Password | GitHub PAT mit `read:packages` Scope |
| Image | `<username>/github-mcp-wrapper:latest` |

---

## Bekannte Einschränkungen

- Der `github-mcp-server` Binary unterstützt **kein `--host` Flag** — der Server lauscht automatisch auf `0.0.0.0`
- Der Binary heisst in den GitHub Releases `github-mcp-server_Linux_x86_64.tar.gz` (nicht `linux_amd64`)
- GitHub App Installation Tokens (`ghs_...`) werden vom Server abgelehnt — deshalb der Wrapper

---

## Copilot Studio Konfiguration

**make.powerapps.com → Agent → Tools → "+ Add a tool" → "Model Context Protocol (MCP)"**

| Feld | Wert |
|---|---|
| **Server name** | `github-mcp-server` |
| **Server description** | `GitHub MCP Server – ermöglicht dem Agent den Zugriff auf GitHub Repositories, Issues, Actions und Projects eurer Organisation.` |
| **Server URL** | `https://<deine-aca-url>/mcp` |
| **Authentication** | API key |
| **Type** | Header |
| **Header name** | `Authorization` |
| **API Key value** | `Bearer github_pat_...` (wird erst beim Anlegen der Connection Reference abgefragt) |

> ⚠️ **Wichtig:** Der API Key Wert muss `Bearer ` (mit Leerzeichen) **vor** dem PAT enthalten.
> Copilot Studio setzt den Header direkt als Wert ein — ohne automatisches `Bearer ` Präfix.
> Also **nicht** nur `github_pat_...` sondern `Bearer github_pat_...`.

Nach dem Speichern werden die Tools automatisch aufgelöst und sind im Agent verfügbar.

---

## Lizenz

MIT, siehe [LICENSE](LICENSE).
