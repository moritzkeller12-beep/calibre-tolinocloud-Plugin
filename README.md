# tolino Cloud Sync für Calibre

Vergleicht Bücher, Buchangaben, Lesestatus und Lesefortschritt zwischen Calibre und der tolino Cloud.

Aktuelle Version: **0.1.11** (Details im [CHANGELOG](CHANGELOG.md)).

## Installation

1. [Plugin-ZIP für 0.1.11 herunterladen](https://github.com/moritzkeller12-beep/calibre-tolinocloud-Plugin/raw/main/tolino_cloud_sync.zip).
2. In Calibre: **Einstellungen → Plugins → Plugin aus Datei laden** und die ZIP auswählen.
3. Calibre neu starten.

Voraussetzung: Calibre 6 oder neuer. Die automatische Anmeldung benötigt
einen Chromium-Browser (Chrome, Chromium, Brave, Edge, Vivaldi oder Opera);
verschlüsselte Web-Reader-Tokens zusätzlich PyCryptodome.

## Benutzung

Plugin öffnen und **Bei tolino anmelden**. Ohne Browser lassen sich Zugangstoken und Gerätekennung in den Einstellungen unter **Erweiterte Angaben** eintragen. Danach **Calibre mit tolino vergleichen** wählen, gewünschte Aktionen auswählen und **Änderungen synchronisieren**. Offene Fälle erscheinen unter **Bücher prüfen**: Dort lassen sich Bücher zuordnen, unterschiedliche Buchangaben klären, Bücher hochladen, tolino-Kopien herunterladen, zur Löschung vormerken oder Unterschiede bei gekauften tolino-Büchern dauerhaft ignorieren.

Unter der Anmeldung zeigt das Dashboard den Ablauf des Refresh-Tokens und die nächste geplante Erneuerung. Ist der Refresh-Token abgelaufen, sperrt das Plugin den Vergleich und bittet um eine neue Anmeldung. Lehnt tolino die Anmeldung ab, steht dort «Anmeldung abgelehnt – bitte neu anmelden.».

Bei einem Konflikt (abweichende Buchangaben zu einer gefundenen tolino-Kopie) speichert ein Haken bei **Hochladen** oder **Buchangaben** zuerst die Zuordnung. **Hochladen** ersetzt dann die vorhandene tolino-Kopie, **Buchangaben** aktualisiert genau diese Kopie.

Die Calibre-Spalten (`#tolino_read`, `#tolino_progress`, `#tolino_ignore`) sind optional. In **Einstellungen …** stehen vorhandene Spalten als «vorhanden»; nur fehlende lassen sich einzeln anlegen – danach Calibre neu starten. Die Zwecke stehen direkt bei jeder Spalte: Lesestatus und Lesefortschritt nur zur Anzeige, `#tolino_ignore` schliesst Bücher mit «Ja» vom Abgleich und Hochladen aus. Beim ersten Öffnen erinnert die Startseite einmal an diese optionalen Spalten; «Verstanden» blendet den Hinweis dauerhaft aus.

Die Buchzuordnung wird je Konto in der Calibre-Bibliothek gespeichert (`metadata.db`). Sie gehört zu einer festen Konto-ID in den Calibre-Einstellungen: Auf einem anderen Computer wird sie nur gefunden, wenn dort dasselbe Konto mit derselben Konto-ID vorhanden ist (also auch die Calibre-Einstellungen mitgenommen wurden). Ein dort neu angelegtes Konto – auch mit gleichem Namen – beginnt leer. **Konto entfernen** löscht Anmeldung und Sync-Stand des Kontos in der geöffneten Bibliothek; andere Bibliotheken behalten ihren Eintrag unter der alten Konto-ID, und ein neu angelegtes Konto erbt ihn nicht. Zugangstoken und Anmeldung stehen weiterhin in den Calibre-Einstellungen. Ein alter Stand aus früheren Versionen (global gespeichert oder in der Bibliothek unter dem Kontonamen) wird beim ersten Öffnen einmalig in die Bibliothek übernommen und erst nach erfolgreichem Schreiben dort entfernt.

Beim Öffnen vergleicht das Plugin automatisch die installierte Version mit dem Stand auf GitHub (`main`) und zeigt das Ergebnis unter «Schliessen»: «Plugin aktuell 0.1.11», «Vorabversion 0.1.11» oder «Update auf 0.1.12 verfügbar». Die Prüfung läuft im Hintergrund und ändert nichts; die neue ZIP lässt sich wie oben beschrieben installieren.

Ohne geöffnetes Calibre erneuert `python3 tools/token_refresh.py` fällige Konten; `--help` nennt die Optionen.

Fehler aus dem tolino-Zugriff enthalten einen Code; die Abhilfe steht in der
[Fehlercodeliste](docs/fehlercodes.md).

## Entwicklung

Tests: `python3 -X dev -m unittest calibre_plugin.test_sync`. Die Qt-Tests benötigen PyQt6, die Token-Tests PyCryptodome; ohne PyQt6 werden die UI-Tests übersprungen. Release-ZIP: `python3 build_plugin.py`.

Lizenz: [GPL-3.0-or-later](LICENSE). Änderungen: [CHANGELOG](CHANGELOG.md).
