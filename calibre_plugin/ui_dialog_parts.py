"""Gemeinsame Bausteine der Vergleichs- und Pruefdialoge."""
from qt.core import QEvent, QStyledItemDelegate, Qt
from .ui_common import _set_enabled


def _selected_rows(table):
    return [index.row() for index in table.selectionModel().selectedRows()]


class _Feedback:
    """Gemeinsamer Rückmelde- und Download-Busy-Hook beider Dialoge."""

    def __init__(self, dialog, label, controls=(), busy_label=None, on_idle=None):
        self.dialog = dialog
        self.label = label
        self.controls = tuple(controls)
        self.busy_label = busy_label
        self.on_idle = on_idle

    def show(self, text):
        self.label.setText(text)
        self.label.setVisible(bool(text))

    def busy(self, busy, text=""):
        _set_enabled(self.dialog, self.controls, not busy)
        if busy:
            message = text or "Verbindung zu tolino …"
            if self.busy_label is not None:
                self.busy_label.setText(message)
            else:
                self.show(message)
        elif self.on_idle is not None:
            self.on_idle()
        else:
            self.show("")


class _CellCheckDelegate(QStyledItemDelegate):
    """Schaltet eine Auswahlzelle beim Klick auf die ganze Zelle um.

    Gezeichnet wird der normale, linksbündige Qt-Indikator; ein eigener
    Paint-Pfad ist weder nötig noch erwünscht.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._last_toggle, self._ignore_release = None, False

    def editorEvent(self, event, model, option, index):
        if event.type() == QEvent.Type.MouseButtonPress:
            self._last_toggle, self._ignore_release = None, False
            return False
        if event.type() == QEvent.Type.MouseButtonDblClick:
            if (self._last_toggle is not None
                    and self._last_toggle[:2] == (model, index)):
                model.setData(self._last_toggle[1], self._last_toggle[2], Qt.ItemDataRole.CheckStateRole)
            self._last_toggle, self._ignore_release = None, True
            return True
        if (event.type() == QEvent.Type.MouseButtonRelease
                and self._ignore_release):
            self._ignore_release = False
            return True
        if event.type() != QEvent.Type.MouseButtonRelease:
            return QStyledItemDelegate.editorEvent(self, event, model, option, index)
        if event.button() != Qt.MouseButton.LeftButton: return False
        flags = model.flags(index)
        required = Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
        if (flags & required) != required: return False
        state = index.data(Qt.ItemDataRole.CheckStateRole)
        previous = state
        checked = getattr(state, 'value', state) == Qt.CheckState.Checked.value
        state = (Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked)
        changed = model.setData(index, state, Qt.ItemDataRole.CheckStateRole)
        if changed:
            self._last_toggle = (model, index, previous)
        return changed
