# Die Goldene Socke

Eine lokale, datengetriebene Preisverleihung mit Prezi-artigen Kamerafahrten. Die Präsentation und der Editor laufen lokal; Impress.js und canvas-confetti werden aus `static/vendor/` geladen.

## Start

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Öffne `http://127.0.0.1:8000/` für die Show und `http://127.0.0.1:8000/edit` zum Verwalten. Für den Zugriff im lokalen Netzwerk kann `--host 0.0.0.0` verwendet werden.

## Inhalte pflegen

Alle Steps liegen in `awards.json`. Unterstützt werden `intro`, `category`, `winner` und `outro`. Kategorien enthalten `title`, `description` und eine `nominees`-Liste; Nominierten-Einträge können neben `name` optional `image` enthalten. Gewinner enthalten `category_id`, `name`, `citation` und optionale `image`-/`sound`-Pfade. Koordinaten werden automatisch abgeleitet. Optionale Werte in `coordinates` (`x`, `y`, `z`, `scale`, `rotate`) überschreiben die jeweilige Position.

Der Editor kann Kategorien und Gewinner anlegen, bearbeiten, sortieren und löschen. Für Nominiertenbilder kann im Feld „Nominierte“ pro Zeile `Name | /static/images/datei.jpg` stehen. Hochgeladene Kategorie- und Gewinnerbilder werden automatisch in `static/images/` gespeichert. Sounddateien werden manuell in `static/audio/` abgelegt und als `/static/audio/datei.mp3` eingetragen.

## Tastatur & Datenschutz

Mit dem Start-Button wird Audio freigeschaltet. Navigation: Pfeiltasten, Leertaste, `PageUp`/`PageDown`; `F` schaltet Vollbild um. Die App hat keine Login-Funktion und ist für den lokalen Gebrauch gedacht. Beim Binden an `0.0.0.0` ist der Editor im Netzwerk erreichbar.