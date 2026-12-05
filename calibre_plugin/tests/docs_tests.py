"""Die Fehlercodeliste und der Quelltext bleiben zusammen.

Jede Meldung vergibt ihren Code im Quelltext; `docs/fehlercodes.md` ist die
Tabelle für den Nutzer. Ein neuer Code ohne Zeile dort fällt hier auf -- und
eine Zeile, deren Code der Quelltext nicht mehr vergibt.
"""
import ast
import os
import re
import unittest

SOURCE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = os.path.join(os.path.dirname(SOURCE_DIR), "docs", "fehlercodes.md")


def error_codes(tree):
    """Konstante ``code=``-Werte aus Aufrufen -- unabhaengig von Quotes.

    Ein Regex auf den Text wuerde einfache/doppelte Anfuehrungszeichen und
    Leerzeichen unterscheiden; der Syntaxbaum kennt nur den Wert. Die
    Auswahl haengt bewusst nicht am Klassennamen: auch eine kuenftige
    Fehlerklasse ohne ``Error``-Suffix bleibt so erfasst.
    """
    codes = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            value = keyword.value
            if (keyword.arg == "code" and isinstance(value, ast.Constant)
                    and isinstance(value.value, str)):
                codes.add(value.value)
    return codes


def source_codes():
    """Alle ``code=``-Werte der Produktivmodule."""
    codes = set()
    for name in sorted(os.listdir(SOURCE_DIR)):
        if not name.endswith(".py"):
            continue
        with open(os.path.join(SOURCE_DIR, name),
                  encoding="utf-8") as handle:
            codes.update(error_codes(ast.parse(handle.read(), name)))
    return codes


def documented_codes(text):
    """Codes aus den Tabellenzeilen -- nur die erste Spalte zählt."""
    return set(re.findall(r"^\|\s*([A-Z][0-9]{2})\s*\|", text,
                          flags=re.MULTILINE))


class ErrorCodeDocsTests(unittest.TestCase):
    """Tabelle und Quelltext nennen dieselben Codes -- in beide Richtungen."""

    def test_source_and_table_name_the_same_codes(self):
        codes = source_codes()
        with open(DOCS, encoding="utf-8") as handle:
            documented = documented_codes(handle.read())
        self.assertTrue(codes)
        self.assertTrue(documented)
        self.assertEqual([], sorted(codes - documented))
        self.assertEqual([], sorted(documented - codes))
