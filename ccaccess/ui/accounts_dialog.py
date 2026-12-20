"""Gestor accesible de múltiples cuentas (Archivo > Cuentas…)."""
from __future__ import annotations

from dataclasses import replace
from urllib.parse import urlsplit

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QVBoxLayout,
)

from ccaccess.ui.account_dialog import AccountDialog
from ccaccess.ui.account_store import Account, account_display_name
from ccaccess.ui.announce import announce
from ccaccess.ui.dialogs import EnterButton, confirm


def _account_row_text(acc: Account) -> str:
    name = account_display_name(acc)
    host = (urlsplit(acc.url).hostname or acc.url).strip()
    details = f"{acc.username} ({host})" if acc.username and host and host not in acc.username else (acc.username or host)
    if details and details != name:
        return f"{name} — {details}"
    return name


class AccountsDialog(QDialog):
    """Lista de cuentas configuradas. Los cambios se aplican solo al pulsar Guardar."""

    def __init__(self, parent=None, accounts: list[Account] | None = None):
        super().__init__(parent)
        self.setWindowTitle("Cuentas")
        self.setMinimumWidth(520)
        self._accounts: list[Account] = [replace(a) for a in (accounts or [])]

        intro = QLabel(
            "Configura una o varias cuentas CardDAV/CalDAV (por ejemplo iCloud, Nextcloud o Radicale). "
            "Los cambios se guardan al pulsar Guardar."
        )
        intro.setWordWrap(True)

        self.list = QListWidget()
        self.list.setAccessibleName("Cuentas configuradas")
        self.list.itemActivated.connect(lambda _item: self.edit_account())
        list_lab = QLabel("&Cuentas configuradas:")
        list_lab.setBuddy(self.list)

        self.btn_add = EnterButton("&Añadir…")
        self.btn_edit = EnterButton("&Editar…")
        self.btn_del = EnterButton("Eli&minar…")
        self.btn_add.clicked.connect(self.add_account)
        self.btn_edit.clicked.connect(self.edit_account)
        self.btn_del.clicked.connect(self.delete_account)

        row = QHBoxLayout()
        for b in (self.btn_add, self.btn_edit, self.btn_del):
            row.addWidget(b)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("&Guardar")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Ca&ncelar")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addWidget(intro)
        lay.addWidget(list_lab)
        lay.addWidget(self.list)
        lay.addLayout(row)
        lay.addWidget(buttons)

        self.setTabOrder(self.list, self.btn_add)
        self.setTabOrder(self.btn_add, self.btn_edit)
        self.setTabOrder(self.btn_edit, self.btn_del)

        self._refresh(0)
        (self.list if self._accounts else self.btn_add).setFocus()

    def _refresh(self, select_row: int = -1) -> None:
        self.list.clear()
        for acc in self._accounts:
            self.list.addItem(_account_row_text(acc))
        has_items = bool(self._accounts)
        self.btn_edit.setEnabled(has_items)
        self.btn_del.setEnabled(has_items)
        if has_items:
            row = max(0, min(select_row, len(self._accounts) - 1))
            self.list.setCurrentRow(row)

    def _selected_index(self) -> int | None:
        row = self.list.currentRow()
        if row < 0 or row >= len(self._accounts):
            QMessageBox.information(self, "Cuentas", "Selecciona primero una cuenta.")
            return None
        return row

    def add_account(self) -> None:
        dlg = AccountDialog(self, title="Añadir cuenta", ok_label="&Aceptar")
        if dlg.exec():
            acc = dlg.account()
            self._accounts.append(acc)
            self._refresh(len(self._accounts) - 1)
            announce(self.list, f"Cuenta {account_display_name(acc)} añadida.")
            self.list.setFocus()

    def edit_account(self) -> None:
        idx = self._selected_index()
        if idx is None:
            return
        dlg = AccountDialog(self, self._accounts[idx], title="Editar cuenta", ok_label="&Aceptar")
        if dlg.exec():
            acc = dlg.account()
            self._accounts[idx] = acc
            self._refresh(idx)
            announce(self.list, f"Cuenta {account_display_name(acc)} actualizada.")
            self.list.setFocus()

    def delete_account(self) -> None:
        idx = self._selected_index()
        if idx is None:
            return
        name = account_display_name(self._accounts[idx])
        if not confirm(
            self,
            "Eliminar cuenta",
            f"¿Quitar la cuenta {name} de CCAccess? Tus contactos y eventos en el servidor no se tocan.",
            "&Eliminar",
        ):
            return
        del self._accounts[idx]
        self._refresh(idx)
        announce(self.list, f"Cuenta {name} eliminada.")
        (self.list if self._accounts else self.btn_add).setFocus()

    def accounts(self) -> list[Account]:
        return [replace(a) for a in self._accounts]
