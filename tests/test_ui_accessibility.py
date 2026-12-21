"""Pruebas de accesibilidad de navegación y foco en la ventana principal (Qt sin pantalla)."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ccaccess.carddav import AddressBook, Contact  # noqa: E402
from ccaccess.ui.main_window import MainWindow  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class FakeClient:
    def __init__(self, data: dict[str, list[Contact]]):
        self.data = data

    def fetch_contacts(self, url: str) -> list[Contact]:
        return list(self.data.get(url, []))


def test_switching_addressbook_keeps_focus_on_combo(app):
    win = MainWindow()
    win.show()
    app.processEvents()
    win._run = lambda fn, done: done(fn())
    win.client = FakeClient(
        {
            "/b1/": [Contact("/1.vcf", "1", "Ana")],
            "/b2/": [Contact("/2.vcf", "2", "Luis")],
        }
    )
    win._on_books([AddressBook("/b1/", "Personal"), AddressBook("/b2/", "Trabajo")])
    assert win.list.count() == 1 and win.list.item(0).text() == "Ana"
    # En la carga inicial sí pasa el foco a la lista
    assert win.focusWidget() is win.list

    # Al enfocar el desplegable y cambiar de libreta, el foco NO salta a la lista
    win.book_combo.setFocus()
    app.processEvents()
    assert win.focusWidget() is win.book_combo
    win.book_combo.setCurrentIndex(1)
    app.processEvents()
    assert win.list.item(0).text() == "Luis"
    assert win.focusWidget() is win.book_combo
    win.close()


def test_initial_contact_load_does_not_steal_focus_from_calendar_tab(app):
    win = MainWindow()
    win.show()
    app.processEvents()
    win._run = lambda fn, done: done(fn())
    win.client = FakeClient({"/b1/": [Contact("/1.vcf", "1", "Ana")]})
    win.tabs.setCurrentIndex(1)
    win.calendar_tab.tree.setFocus()
    app.processEvents()

    win._on_books([AddressBook("/b1/", "Personal")])
    app.processEvents()
    assert win.tabs.currentIndex() == 1
    assert win.focusWidget() is win.calendar_tab.tree
    win.close()


def test_stale_addressbook_response_is_discarded(app):
    win = MainWindow()
    pending = []
    win._run = lambda fn, done: pending.append((fn, done))
    win.client = FakeClient(
        {
            "/b1/": [Contact("/1.vcf", "1", "Primero")],
            "/b2/": [Contact("/2.vcf", "2", "Segundo")],
        }
    )
    win.book_combo.blockSignals(True)
    win.book_combo.addItem("B1", "/b1/")
    win.book_combo.addItem("B2", "/b2/")
    win.book_combo.blockSignals(False)

    win.book_combo.setCurrentIndex(0)
    win._load_contacts()
    win.book_combo.setCurrentIndex(1)  # dispara segunda carga

    # Llega primero la respuesta nueva (/b2/) y después la antigua (/b1/)
    fn2, done2 = pending[-1]
    fn1, done1 = pending[0]
    done2(fn2())
    done1(fn1())
    assert [win.list.item(i).text() for i in range(win.list.count())] == ["Segundo"]


def test_status_bar_is_per_tab_and_survives_clear_and_status_tip(app):
    from PySide6.QtGui import QStatusTipEvent

    win = MainWindow()
    win.show()
    app.processEvents()

    # Contactos (pestaña 0) activa: un mensaje de Calendario (pestaña 1) no la sobrescribe
    win.say("12 contactos cargados.", tab=0)
    win.calendar_tab._say("5 eventos en la agenda.")
    assert win.statusBar().currentMessage() == "12 contactos cargados."

    # Simular que Qt limpia la barra tras abrir un menú o saltar un aviso modal (QStatusTipEvent vacío / clearMessage)
    app.sendEvent(win, QStatusTipEvent(""))
    assert win.statusBar().currentMessage() == "12 contactos cargados."
    win.statusBar().clearMessage()
    assert win.statusBar().currentMessage() == "12 contactos cargados."

    # Al cambiar a Calendario se muestra el estado propio de Calendario y viceversa
    win.tabs.setCurrentIndex(1)
    assert win.statusBar().currentMessage() == "5 eventos en la agenda."
    win.tabs.setCurrentIndex(0)
    assert win.statusBar().currentMessage() == "12 contactos cargados."
    win.close()
