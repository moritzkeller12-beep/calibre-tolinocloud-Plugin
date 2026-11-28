# Änderungen

## 0.1.10

- **Die Browser-Anmeldung startet auch, wenn der Starter vor dem Browser endet.** Unter Windows ist der gestartete Prozess nur ein Starter: er endet nach gemessen 0,15 s, der DevTools-Port antwortet erst nach rund 0,5 s. Das Plugin wartet diese kurze Frist ab, statt den Kandidaten fälschlich als «reagiert nicht» zu verwerfen; unter Linux gilt dasselbe für einen Flatpak-/Snap-Wrapper.
- **Das Anmeldefenster schliesst auch bei gesperrten Profildateien.** Windows gibt die Cache-Dateien erst kurz nach dem Browserende frei (WinError 32); das Temp-Profil wird jetzt mit Wiederholungen entfernt. Bleibt der Ordner trotzdem gesperrt, gilt das Fenster als geschlossen und die nächste Anmeldung wird nicht mehr mit «Das vorherige Anmeldefenster konnte nicht sicher geschlossen werden» blockiert.
- **Die Tests laufen auch unter Windows.** POSIX-spezifische Prozessgruppen-Tests werden dort übersprungen, die Linux- und macOS-Fixtures bauen ihre Pfade mit `os.path.join`, und die Qt-Tests nutzen einen Ersatz für `QTest`, wenn Calibres PyQt6 die `Qt6Test`-DLL nicht mitbringt.
- **Intern:** Die Plattformunterschiede beim Browserstart stehen an einer Stelle (`_POSIX`, `_browser_spawn_options`, `_browser_group`, `_kill_browser`) statt verteilt im Code.

## 0.1.09

- **Anmeldung bleibt auch bei parallelen Calibre-Instanzen stabil.** Login, Relogin und Token-Erneuerung teilen sich eine Dateisperre; unter Windows wird auch eine längere Sperre abgewartet, statt die Anmeldung abzubrechen.
- **Sitzungen halten länger und erneuern sparsamer.** Ein gültiger Access-Token wird mit Ablaufzeit gespeichert und wiederverwendet. Keep-alive und Gültigkeitsprüfung richten sich nach der echten Token-Laufzeit; bei starker Uhrabweichung gilt die relative Laufzeit. Beim Erneuern wird der Scope des Tokens mitgeschickt; nach einer Ablehnung wird einmal der inzwischen gespeicherte Token versucht, und nur der abgelehnte Token verschwindet.
- **Neue Anmeldung erbt keinen alten Zugang.** Nach einem neuen Login gilt der gespeicherte Access-Token des vorherigen Kontos nicht weiter; eine reine Token-Erneuerung behält ihn.
- **Fällige Sitzungen werden wirklich erneuert.** Der Keep-alive tauscht den Refresh-Token auch dann, wenn noch ein gültiger Access-Token vorliegt — sonst würde die Sitzung trotz laufendem Keep-alive ablaufen.
- **Zugangsdaten und Hintergrund-Refresh sind abgesichert.** Einstellungs- und Sperrdatei sind unter POSIX nur für den Benutzer lesbar. `tools/token_refresh.py` erneuert fällige Konten auch ohne geöffnetes Calibre.
- **Cloud-Antworten ohne Patch gelten als leerer Stand.** Antwortet tolino mit gültiger Revision, aber ohne `patches`, wertet das Plugin das als leere Markierungsliste statt als Fehler. Fehlende Revision, `patches: null` oder ein falscher Typ brechen weiterhin mit einem Hinweis ab.
- **Das Dashboard schliesst kontrolliert.** Esc nutzt denselben Weg wie das Fensterkreuz: Zuerst werden die sichtbaren Einstellungen gesichert, erst danach wird ein laufender Sync abgebrochen. Scheitert das Speichern, bleibt das Fenster mit einer Meldung offen.
- **Die Einstellungen einer frischen Installation lassen sich speichern.** Solange noch kein Konto gespeichert war, zielte das Sichern des virtuellen Standardkontos auf einen fehlenden Datensatz und brach mit `IndexError` ab; jetzt wird das Konto beim ersten Sichern angelegt.
- **Intern aufgeräumt.** Private Helfer mit nur einem Aufrufer und doppelte Testschritte wurden zusammengeführt, die README auf Installation, Benutzung und Entwicklung reduziert; die CI prüft zusätzlich Python 3.10.

## 0.1.08

- **Anmeldung und Token-Eingabe sind klarer.** Abgelehnte Zugänge zeigen «Anmeldung abgelehnt – bitte neu anmelden.» statt «Angemeldet.». Ein eingetippter Token wird mit «Speichern und schliessen» übernommen; Enter speichert, und ohne erkennbaren Buchhändler bleibt das Fenster offen, damit nichts verloren geht.
- **Calibre-Spalten werden einzeln verwaltet.** Jeder Anlegen-Knopf prüft nur seine eigene Spalte und legt sie über Calibres `create_custom_column` an; danach ist ein Neustart nötig, ein zweiter Klick erzeugt keine Dublette. Bibliotheken ohne `library_id` werden über den `dbpath` getrennt; `#tolino_id` bleibt eine informative Spalte. Alte `#tolino_id`- und `dbpath`-Migrationspfade entfallen, Konten und Tokens bleiben erhalten.
- **Ersetzte Cloud-Kopien hinterlassen keinen alten Lesestand.** Nach dem Upload werden Lesestatus und Fortschritt der alten Kopie geleert; eine neue Lesemarke geht nicht an die gelöschte Kopie. Beide Spalten werden getrennt geschrieben, damit ein Fehler die andere nicht blockiert.
- **Speicherfehler werden nicht mehr als Erfolg gemeldet.** Token, Anmeldung, Einstellungen, Sync-Zustand, Geräte-ID, Buchhändler, Abmeldung und Kontoänderungen brechen sichtbar ab. Ein nicht gesicherter Zwischenstand verhindert das Löschen der alten Cloud-Kopie; ein Token bleibt im Feld, das Einstellungsfenster bleibt offen.
- **Teilstände und Einstellungen bleiben konsistent.** Abgebrochene Metadaten- oder Serienänderungen behalten bereits bestätigte Änderungen. Änderungen aus einem zweiten Calibre-Fenster sind sofort sichtbar; halbe oder unlesbare Stände werden nicht übernommen. Eine Dateisperre serialisiert Schreibvorgänge, mit lokalem Lock als Fallback.
- **Sicherheit und Datenkonsistenz verbessert.** Der CDP-Handshake prüft `Sec-WebSocket-Accept`, `Upgrade` und `Connection`; ein beendeter Flatpak-/Snap-Wrapper hält den Port nicht fälschlich frei. Feldweise Sicherungen verhindern, dass parallele Läufe fremde Zuordnungen überschreiben; unvollständige Cloud-Antworten brechen ab, neue Cloud-IDs erben keinen alten Lesestand, und Downloads überschreiben keine Datei ohne Rückfrage.

## Frühere Versionen (0.1.00 – 0.1.07)

Version 0.1.00 führte den Abgleich zwischen Calibre und tolino ein: Upload von Büchern und Metadaten, Lesestatus, Serien-Sammlungen und Downloads, mit ausdrücklich bestätigten Cloud-Löschungen und getrennten Konten. Danach folgten zuverlässig gefüllte `#tolino_id`-Zuordnungen und Hintergrund-Downloads (0.1.01), kontobezogene Zuordnungen und eine robustere Browser-/Token-Verwaltung (0.1.02), die optionale Spalte `#tolino_ignore` und einzeln anlegbare Calibre-Spalten (0.1.03), die Trennung von Lese- und Sync-Schritten (0.1.04), ein Build ohne Kommentare sowie sichtbare Zustands- und Anmeldefehler (0.1.05), kontobezogene Lesestände samt `#tolino_progress` (0.1.06), funktionierende Cover-Uploads und ein aufgeräumtes Vergleichsfenster (0.1.07).
