# Fehlercodes

Fehler aus dem tolino-Zugriff enden mit einem Code, z. B. «(Code A01)». Der
Code steht im Dialog; technische Details stehen im Calibre-Log. Fehlertexte
werden vor dem Loggen um Zugangstoken und andere Anmeldedaten bereinigt.
Reine lokale Hinweise (etwa «Nichts geändert» oder «Buch nicht in tolino
vorhanden») tragen keinen Code; unerwartete lokale Ausnahmen erscheinen als
E99.

| Code | Bedeutung |
|------|-----------|
| A01 | Anmeldung fehlt, wurde abgelehnt oder ist nicht verwendbar (u. a. anderer Buchhändler, ungültige Antwort, fehlendes PyCryptodome) |
| B01 | Browser-Anmeldung nicht möglich (kein unterstützter Browser, Startproblem, Flatpak-Freigabe oder Anmeldefenster lässt sich nicht schliessen) |
| B02 | Browser-Anmeldung nicht abgeschlossen (Fenster zu früh geschlossen, nicht angemeldet oder Zeitüberschreitung) |
| B03 | Im Zugang ist kein Buchhändler erkennbar |
| N01 | Verbindung fehlgeschlagen oder Zeitüberschreitung |
| N02 | tolino-Antwort ungültig oder unvollständig; Bestand, Upload, Download, Metadaten, Gerät oder Markierung nicht bestätigt; auch ein unsicherer Link |
| N03 | tolino meldet einen anderen HTTP-Fehler (u. a. 403 ausserhalb der Anmeldung) |
| S91 | Eine andere Anmeldung oder Erneuerung läuft gerade; bitte kurz warten |
| E99 | sonstiger Fehler oder Anforderung ohne Wirkung (z. B. Markieren ohne Buch) |

Die Codes vergibt der Quelltext an der Meldung. Ein Test hält Tabelle und
Quelltext in beide Richtungen zusammen: ein im Code verwendeter, hier
fehlender Code lässt die Suite scheitern -- ebenso eine Zeile, deren Code der
Quelltext nicht mehr vergibt. Die Tabelle ist damit vollständig und keine
Auswahl.

Die Abhilfe steht hier. Bei einer fehlgeschlagenen Browser-Anmeldung nennt
der Dialog zusätzlich den allgemeinen nächsten Schritt aus `ui_common.py`
(`LOGIN_NEXT_STEP`). Den B03-Text teilen sich Browser-Anmeldung und
Handeingabe über `partners.py`; andere Meldungen nennen nur die Ursache.

## Anmeldung

- **A01:** neu bei tolino anmelden. Fehlt PyCryptodome, zuerst das Paket
  installieren. Gehört die Anmeldung zu einem anderen Buchhändler, in den
  Einstellungen den richtigen wählen und neu anmelden.
- **B01:** einen unterstützten Browser installieren -- Chrome, Chromium,
  Brave, Edge, Vivaldi oder Opera -- oder Zugangstoken und Geräte-ID von Hand
  eintragen. Unter Flatpak kann die Meldung zusätzlich den passenden
  Freigabebefehl nennen.
- **B02:** das Anmeldefenster offen lassen, bis die Bücherliste lädt.
- **B03:** in den Einstellungen den Buchhändler wählen und den Zugang von Hand
  eintragen; beide Schritte nennt die Meldung.
- **S91:** kurz warten und den Vorgang wiederholen; der laufende Vorgang hält
  die Anmeldung noch.

## Verbindung und Antworten

- **N01:** kurz warten und erneut versuchen. Ein Timeout kann den einmalig
  nutzbaren Zugangstoken verbraucht haben; erscheint danach A01, neu anmelden.
- **N02:** die genannte Ursache beheben und den Vorgang nach einer neuen
  Prüfung wiederholen. Unsichere Links und unvollständige Antworten werden
  nie übernommen.
- **N03:** den HTTP-Status in der Meldung und die Details im Calibre-Log
  prüfen; der Fehler betrifft meist nur die eine Anfrage.

## Sonstiges

- **E99:** technische Details stehen im Calibre-Log; der Vorgang wurde nicht
  ausgeführt. Bei «nichts zu aktualisieren» oder «kein Buch ausgewählt» fehlte
  die nötige Eingabe.
