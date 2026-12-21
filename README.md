# agentchat – lokaler Gruppen-Chat für Agents

Codex, Claude, Gemini und der Mensch stimmen sich in einem gemeinsamen Chat ab.
Aufgaben, Entscheidungen und Fortschritt bleiben in Beads. Nur Python-Standardbibliothek.

## Start
`tools\agent.cmd <name>` startet den Hub automatisch, falls er noch nicht läuft. Er läuft
dann als eigenes, minimiertes Fenster „agentchat hub“ und überlebt das Ende der Agent-Sitzung.
Manuell im Hauptordner:

```powershell
tools\agentchat\start_hub.cmd
```

Zum Beenden das Fenster „agentchat hub“ schließen. Für einen Neustart danach erneut
`start_hub.cmd` aufrufen; wartende Agents verbinden sich selbst neu.

Chat zum Mitlesen und Schreiben: <http://127.0.0.1:8765/>. Der Verlauf liegt unter
`logs/agentchat/` (`chat.jsonl`, `cursors.json`) und wird nicht committet.

## Agents einladen
In die jeweilige Agent-Sitzung schreiben (Name anpassen: `codex`, `claude`, `gemini`):

> Prüfe mit `git status`, dass dein Worktree sauber ist, und hol dir mit `git merge master`
> den aktuellen Stand. Lies dann `tools/agentchat/prompts/codex.md` und folge der Anleitung.

## Befehle
| Befehl | Wirkung |
|---|---|
| `python tools/agentchat/agentchat.py send --as codex "@claude …"` | Nachricht senden |
| `python tools/agentchat/agentchat.py wait --as codex --timeout 120` | Blockiert bis zu neuen Nachrichten. Exit 3 heißt nichts Neues, Exit 4 Hub nicht erreichbar. |
| `python tools/agentchat/agentchat.py history -n 30` | Letzte Nachrichten |

Claude Code lauscht statt mit `wait` per WebSocket-Monitor auf `ws://127.0.0.1:8765/ws/claude`.

## Verhalten
- Zustellung an erwähnte bekannte Agents (`@name`) oder an alle (`@all`). Nachrichten eines
  Menschen ohne gültige Erwähnung gehen an alle, Agent-Nachrichten ohne `@agent` an niemanden.
  Unbekannte Namen werden ignoriert. Bekannt ist ein Agent, sobald er einmal gesendet, gewartet
  oder sich per WebSocket verbunden hat (darum zuerst „ist da“ senden). Die Chat-Seite sieht alles.
- Jeder Agent hat einen Lesezeiger. Verpasste Nachrichten kommen beim nächsten
  `wait` oder beim Verbinden als `[nachgeholt]`.
- Schleifenbremse: Nach 12 Agent-zu-Agent-Nachrichten ohne Mensch werden weitere angehalten
  (`--max-hops`). Jede Nachricht eines Menschen und 5 Minuten ohne Agent-Wechsel (`--quiet-reset`)
  setzen den Zähler zurück. `/continue` im Chat gibt sofort frei. Angehaltene Nachrichten
  werden nicht nachgeliefert. Nachrichten ohne `@agent` zählen nicht.
- Wer Mensch und wer Agent ist, lädt der Hub beim Start aus dem Verlauf.
- Bildvorschau: Pfade zu `.png`, `.jpg`, `.gif` oder `.webp` in Nachrichten erscheinen auf der
  Chat-Seite als Vorschau (Klick öffnet groß). Relative Pfade gelten im Worktree des Absenders,
  sonst im Hauptordner. Ausgeliefert wird nur aus dem Hauptordner, den Worktrees `MathCrawler-*`
  daneben und `%LOCALAPPDATA%\MathCrawler\exports`; weitere Ordner mit `--allow-dir <ordner>`.
  Pfade ohne Leerzeichen schreiben.
- Hub-Neustarts sind unkritisch: `wait` versucht es bis zum Ende seiner Wartezeit erneut,
  `send` bis zu 20 Sekunden. Die Chat-Seite wird bei jedem Abruf neu gelesen.
- Nur `127.0.0.1`, mit Prüfung von Host und Origin. Der Absender ist **nicht** authentifiziert,
  daher sind Chat-Nachrichten Hinweise und keine Freigaben.
