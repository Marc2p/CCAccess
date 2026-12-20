from dataclasses import dataclass, replace

from PySide6.QtCore import QObject, QSettings, QThread, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QHBoxLayout,
    QPlainTextEdit,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ccaccess.caldav_client import CalDavClient, Calendar, caldav_url_from
from ccaccess.carddav import AddressBook, CardDavClient, Contact, DavError, describe_vcard
from ccaccess.ui.calendar_tab import CalendarSource, CalendarTab
from ccaccess.ui.account_dialog import AccountDialog
from ccaccess.ui.accounts_dialog import AccountsDialog
from ccaccess.ui.contact_dialog import ALL_BOOKS, ContactDialog
from ccaccess import exchange
from ccaccess.textutil import fold
from ccaccess.ui.dialogs import (
    EnterButton,
    ask_choice,
    confirm,
    make_readonly_navigable,
    report_import,
)
from ccaccess.ui.account_store import (
    Account,
    account_display_name,
    clear_accounts,
    load_accounts,
    save_accounts,
)
from ccaccess.ui.announce import announce
from ccaccess.ui.manual_dialog import ManualDialog
from ccaccess import __version__, updater

CONTACT_ROLE = 256  # Qt.UserRole
BOOK_SOURCE_ROLE = 257  # BookSource propietario del contacto


@dataclass
class BookSource:
    """Asocia una libreta de direcciones con su cuenta y su cliente."""

    account: Account
    client: object
    book: AddressBook
    display_name: str


class Worker(QObject):
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    @Slot()
    def run(self):
        try:
            self.done.emit(self.fn())
        except (DavError, updater.UpdateError) as e:
            self.failed.emit(str(e))
        except Exception as e:  # noqa: BLE001
            self.failed.emit(f"Error inesperado: {e}")


class MainWindow(QMainWindow):
    _invoke = Signal(object, object)

    def __init__(self):
        super().__init__()
        self._invoke.connect(self._do_invoke)
        self.setWindowTitle("CCAccess")
        self.resize(900, 600)
        self.accounts: list[Account] = []
        self.account: Account | None = None
        self.client: CardDavClient | None = None
        self.books: list[BookSource] = []
        self.contacts: list[Contact] = []
        self._contact_sources: dict[int, BookSource] = {}
        self._jobs: list[tuple[QThread, Worker]] = []

        self.book_combo = QComboBox()
        self.book_combo.currentIndexChanged.connect(self._load_contacts)
        book_label = QLabel("&Libreta de direcciones:")
        book_label.setBuddy(self.book_combo)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Escribe para filtrar")
        self.search.textChanged.connect(self._refresh_list)
        search_label = QLabel("&Buscar contacto:")
        search_label.setBuddy(self.search)

        self.list = QListWidget()
        self.list.setAccessibleName("Contactos")
        self.list.currentItemChanged.connect(self._show_detail)
        list_label = QLabel("&Contactos:")
        list_label.setBuddy(self.list)

        self.detail = QPlainTextEdit()
        make_readonly_navigable(self.detail)
        self.detail.setAccessibleName("Detalles del contacto")
        detail_label = QLabel("&Detalles:")
        detail_label.setBuddy(self.detail)

        left = QWidget()
        ll = QVBoxLayout(left)
        for w in (book_label, self.book_combo, search_label, self.search, list_label, self.list):
            ll.addWidget(w)
        self.btn_new = EnterButton("N&uevo…")
        self.btn_edit = EnterButton("&Editar…")
        self.btn_del = EnterButton("Eli&minar…")
        self.btn_new.clicked.connect(self.new_contact)
        self.btn_edit.clicked.connect(self.edit_contact)
        self.btn_del.clicked.connect(self.delete_contact)
        self.list.itemActivated.connect(lambda _item: self.edit_contact())
        row = QHBoxLayout()
        for b in (self.btn_new, self.btn_edit, self.btn_del):
            row.addWidget(b)
        ll.addLayout(row)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.addWidget(detail_label)
        rl.addWidget(self.detail)
        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        self.calendar_tab = CalendarTab(self._run, self.say, self._run_silent)
        self.tabs = QTabWidget()
        self.tabs.addTab(split, "&Contactos")
        self.tabs.addTab(self.calendar_tab, "C&alendario")
        self.setCentralWidget(self.tabs)

        self.setTabOrder(self.book_combo, self.search)
        self.setTabOrder(self.search, self.list)
        self.setTabOrder(self.list, self.btn_new)
        self.setTabOrder(self.btn_new, self.btn_edit)
        self.setTabOrder(self.btn_edit, self.btn_del)
        self.setTabOrder(self.btn_del, self.detail)

        self._build_menu()
        self.statusBar().showMessage("Listo.")

    def _build_menu(self) -> None:
        m = self.menuBar().addMenu("&Archivo")
        acc = QAction("&Cuentas…", self)
        acc.setShortcut(QKeySequence("Ctrl+Shift+A"))
        acc.triggered.connect(self.edit_accounts)
        wipe = QAction("&Borrar datos guardados…", self)
        wipe.triggered.connect(self.wipe_data)
        ref = QAction("&Actualizar", self)
        ref.setShortcut(QKeySequence.StandardKey.Refresh)
        ref.triggered.connect(self.connect_account)
        quit_ = QAction("&Salir", self)
        quit_.setShortcut(QKeySequence.StandardKey.Quit)
        quit_.triggered.connect(self.close)
        self.act_reminders = QAction("Avisos de &eventos", self)
        self.act_reminders.setCheckable(True)
        self.act_reminders.setChecked(bool(QSettings("CCAccess", "CCAccess").value("reminders/enabled", True, type=bool)))
        self.calendar_tab.reminders_enabled = self.act_reminders.isChecked()
        self.act_reminders.toggled.connect(self._toggle_reminders)
        imp = QAction("&Importar…", self)
        imp.setShortcut(QKeySequence("Ctrl+Shift+I"))
        imp.triggered.connect(self.import_items)
        exp = QAction("E&xportar…", self)
        exp.setShortcut(QKeySequence("Ctrl+Shift+E"))
        exp.triggered.connect(self.export_items)
        m.addActions([acc, ref, wipe, self.act_reminders])
        m.addSeparator()
        m.addActions([imp, exp])
        m.addSeparator()
        m.addAction(quit_)

        e = self.menuBar().addMenu("&Elemento")
        for text, key, slot in (
            ("&Nuevo…", "Ctrl+N", self.new_item),
            ("&Editar…", "Ctrl+E", self.edit_item),
            ("E&liminar…", "Del", self.delete_item),
        ):
            act = QAction(text, self)
            act.setShortcut(QKeySequence(key))
            act.triggered.connect(slot)
            e.addAction(act)

        s = self.menuBar().addMenu("&Ir a")
        f = QAction("&Buscar contacto", self)
        f.setShortcut(QKeySequence("Ctrl+F"))
        f.triggered.connect(self.search.setFocus)
        lst = QAction("&Lista de contactos", self)
        lst.setShortcut(QKeySequence("Ctrl+L"))
        lst.triggered.connect(self.list.setFocus)
        t1 = QAction("Pestaña de c&ontactos", self)
        t1.setShortcut(QKeySequence("Ctrl+1"))
        t1.triggered.connect(lambda: self.tabs.setCurrentIndex(0))
        t2 = QAction("Pestaña de c&alendario", self)
        t2.setShortcut(QKeySequence("Ctrl+2"))
        t2.triggered.connect(lambda: self.tabs.setCurrentIndex(1))
        fe = QAction("Buscar e&vento", self)
        fe.setShortcut(QKeySequence("Ctrl+Shift+F"))
        fe.triggered.connect(lambda: self._focus_calendar(self.calendar_tab.search))
        gd = QAction("Ir a &fecha del calendario", self)
        gd.setShortcut(QKeySequence("Ctrl+G"))
        gd.triggered.connect(lambda: self._focus_calendar(self.calendar_tab.goto_date))
        s.addActions([f, lst, fe, gd, t1, t2])

        h = self.menuBar().addMenu("A&yuda")
        upd = QAction("&Buscar actualizaciones…", self)
        upd.triggered.connect(lambda: self.check_updates(manual=True))
        about = QAction("&Acerca de CCAccess", self)
        about.triggered.connect(
            lambda: QMessageBox.information(self, "CCAccess", f"CCAccess {__version__}")
        )
        manual = QAction("Ver &manual", self)
        manual.setShortcut(QKeySequence("F1"))
        manual.triggered.connect(lambda: ManualDialog(self).exec())
        h.addActions([manual, upd, about])

    def _focus_calendar(self, widget) -> None:
        self.tabs.setCurrentIndex(1)
        widget.setFocus()

    def _toggle_reminders(self, on: bool) -> None:
        QSettings("CCAccess", "CCAccess").setValue("reminders/enabled", on)
        self.calendar_tab.reminders_enabled = on
        if on:
            self.calendar_tab.refresh_reminders()
        self.say("Avisos de eventos activados." if on else "Avisos de eventos desactivados.")

    # --- estado -----------------------------------------------------------
    def say(self, text: str) -> None:
        self.statusBar().showMessage(text)
        announce(self.statusBar(), text)

    @Slot(object, object)
    def _do_invoke(self, fn, arg) -> None:
        fn(arg)

    def _start_job(self, fn, on_done, on_fail) -> None:
        """Ejecuta fn en un hilo. on_done/on_fail se llaman SIEMPRE en el hilo principal."""
        thread = QThread(self)
        worker = Worker(fn)
        worker.moveToThread(thread)
        job = (thread, worker)
        thread.started.connect(worker.run)
        # Las lambdas/funciones sueltas se ejecutarían en el hilo del worker;
        # la señal de la ventana las reenvía al hilo principal.
        worker.done.connect(lambda r: self._invoke.emit(on_done, r))
        if on_fail is not None:
            worker.failed.connect(lambda m: self._invoke.emit(on_fail, m))
        worker.done.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(lambda: self._invoke.emit(lambda _r: self._jobs.remove(job), None))
        self._jobs.append(job)
        thread.start()

    def _run(self, fn, on_done) -> None:
        self._start_job(fn, on_done, self._on_error)

    def _on_error(self, msg: str) -> None:
        self.say(f"Error: {msg}")
        QMessageBox.warning(self, "CCAccess", msg)

    # --- actualizaciones --------------------------------------------------
    def check_updates(self, manual: bool = False) -> None:
        if manual:
            self.say("Buscando actualizaciones…")

        def done(update) -> None:
            if update is None:
                if manual:
                    self.say("Ya tienes la última versión.")
                    QMessageBox.information(
                        self, "CCAccess", f"Ya tienes la última versión ({__version__})."
                    )
                return
            self._offer_update(update)

        if manual:
            self._run(updater.check_latest, done)
        else:
            self._run_silent(updater.check_latest, done)

    def _offer_update(self, update) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("Actualización disponible")
        box.setText(f"Hay una versión nueva: {update.version} (tienes {__version__}).")
        if update.notes:
            box.setInformativeText(update.notes[:1500])
        auto = updater.can_self_update()
        yes = box.addButton(
            "&Actualizar ahora" if auto else "&Abrir página de descarga",
            QMessageBox.ButtonRole.AcceptRole,
        )
        later = box.addButton("&Más tarde", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(yes)
        box.setEscapeButton(later)
        box.exec()
        if box.clickedButton() is not yes:
            return
        if not auto:
            QDesktopServices.openUrl(QUrl(updater.RELEASES_URL))
            return
        self.say("Descargando actualización…")

        def installed(_r) -> None:
            self.say("Actualización lista. La aplicación se reiniciará.")
            QApplication.quit()

        self._run(lambda: updater.install_and_restart(update), installed)

    def _run_silent(self, fn, on_done) -> None:
        """Como _run pero sin avisar si falla (comprobación automática al arrancar)."""
        self._start_job(fn, on_done, None)

    # --- cuentas ----------------------------------------------------------
    def _clear_views(self) -> None:
        self.client = None
        self.books = []
        self.contacts = []
        self._contact_sources = {}
        self.book_combo.blockSignals(True)
        self.book_combo.clear()
        self.book_combo.blockSignals(False)
        self.list.clear()
        self.detail.clear()
        self.calendar_tab.clear_all()

    def _make_clients(self, acc: Account) -> tuple[CardDavClient, CalDavClient]:
        return (
            CardDavClient(acc.url, acc.username, acc.password),
            CalDavClient(acc.caldav_url or caldav_url_from(acc.url), acc.username, acc.password),
        )

    def start(self) -> None:
        if updater.is_frozen():
            QTimer.singleShot(3000, self.check_updates)
        self.accounts = [a for a in load_accounts() if a.password]
        self.account = self.accounts[0] if self.accounts else None
        if self.accounts:
            self.connect_accounts()
        else:
            # En el primer arranque abrir directamente el formulario de añadir cuenta.
            dlg = AccountDialog(self)
            if dlg.exec():
                self.accounts = save_accounts([dlg.account()])
                self.account = self.accounts[0] if self.accounts else None
                self.connect_accounts()

    def edit_accounts(self) -> None:
        dlg = AccountsDialog(self, self.accounts)
        if dlg.exec():
            self.accounts = save_accounts(dlg.accounts())
            self.account = self.accounts[0] if self.accounts else None
            if self.accounts:
                self.connect_accounts()
            else:
                self._clear_views()
                self.say("No hay cuentas configuradas.")

    edit_account = edit_accounts

    def wipe_data(self) -> None:
        if not confirm(
            self,
            "Borrar datos guardados",
            "Se borrarán del disco todas las cuentas y contraseñas guardadas. "
            "Tus contactos y eventos en los servidores no se tocan. ¿Continuar?",
            "&Borrar",
        ):
            return
        clear_accounts()
        self.accounts = []
        self.account = None
        self._clear_views()
        self.say("Datos guardados borrados.")
        QMessageBox.information(self, "CCAccess", "Datos guardados borrados.")

    def connect_accounts(self) -> None:
        accounts = list(self.accounts)
        if not accounts and self.account:
            accounts = [self.account]
        if not accounts:
            return self.edit_accounts()
        multi = len(accounts) > 1
        pairs = [(acc, *self._make_clients(acc)) for acc in accounts]
        self.client = pairs[0][1]
        self.say("Conectando con los servidores…" if multi else "Conectando con el servidor…")
        self.detail.setPlainText("Conectando con los servidores…" if multi else "Conectando con el servidor…")

        def discover_all_books() -> tuple[list[BookSource], list[str]]:
            sources: list[BookSource] = []
            errors: list[str] = []
            for acc, card_client, _cal_client in pairs:
                acc_name = account_display_name(acc)
                try:
                    found = card_client.discover_addressbooks()
                except DavError as e:
                    if not multi:
                        raise
                    errors.append(f"{acc_name}: {e}")
                    continue
                for b in found:
                    dname = f"{b.name} ({acc_name})" if multi else b.name
                    sources.append(BookSource(acc, card_client, b, dname))
            if errors and not sources:
                raise DavError("; ".join(errors))
            return sources, errors

        self._run(discover_all_books, self._on_books_result)

        def discover_all_calendars() -> tuple[list[CalendarSource], list[str]]:
            cal_sources: list[CalendarSource] = []
            errors: list[str] = []
            for acc, _card_client, cal_client in pairs:
                acc_name = account_display_name(acc)
                try:
                    found = cal_client.discover_calendars()
                except DavError as e:
                    errors.append(f"{acc_name}: {e}" if multi else str(e))
                    continue
                for c in found:
                    cal = replace(c, name=f"{c.name} ({acc_name})") if multi else c
                    cal_sources.append(CalendarSource(cal_client, cal))
            return cal_sources, errors

        # Un fallo del calendario no debe tapar los contactos (ni al revés): va a la barra de estado.
        self._start_job(
            discover_all_calendars,
            self._on_calendars_result,
            lambda msg: self.say(f"Calendarios: {msg}"),
        )

    connect_account = connect_accounts

    def _on_calendars_result(self, payload: tuple[list[CalendarSource], list[str]]) -> None:
        cal_sources, errors = payload
        if cal_sources:
            self.calendar_tab.set_calendar_sources(cal_sources)
        else:
            self.calendar_tab.clear_all()
        if errors:
            hint = (
                " Si usas iCloud u otro proveedor con otra dirección para calendarios, indícala en Cuentas."
                if len(self.accounts) <= 1
                else ""
            )
            self.say(f"Calendarios: {'; '.join(errors)}{hint}")
        elif not cal_sources:
            self.say("No se encontraron calendarios.")

    def _on_books_result(self, payload: tuple[list[BookSource], list[str]]) -> None:
        sources, errors = payload
        self.books = sources
        self.book_combo.blockSignals(True)
        self.book_combo.clear()
        if len(sources) > 1:
            self.book_combo.addItem("Todas las libretas", None)
        for s in sources:
            self.book_combo.addItem(s.display_name, s)
        self.book_combo.blockSignals(False)
        if not sources:
            self.say("No se encontraron libretas de direcciones.")
            QMessageBox.information(
                self,
                "CCAccess",
                "Conexión correcta, pero no se encontraron libretas de direcciones. "
                "Prueba con otra URL, por ejemplo https://dav.mailbox.org/carddav/",
            )
            return
        if errors:
            self.say(f"{len(sources)} libretas encontradas. Error en: {'; '.join(errors)}")
        else:
            self.say(f"{len(sources)} libreta{'s' if len(sources) != 1 else ''} encontrada{'s' if len(sources) != 1 else ''}.")
        self._load_contacts()

    # --- CRUD ---------------------------------------------------------------
    def new_item(self) -> None:
        (self.new_contact if self.tabs.currentIndex() == 0 else self.calendar_tab.new_event)()

    def edit_item(self) -> None:
        (self.edit_contact if self.tabs.currentIndex() == 0 else self.calendar_tab.edit_event)()

    def delete_item(self) -> None:
        (self.delete_contact if self.tabs.currentIndex() == 0 else self.calendar_tab.delete_event)()

    def _current_contact_with_source(self) -> tuple[Contact | None, BookSource | None]:
        item = self.list.currentItem()
        if item is None:
            QMessageBox.information(self, "CCAccess", "Selecciona primero un contacto.")
            return None, None
        c: Contact = item.data(CONTACT_ROLE)
        src = item.data(BOOK_SOURCE_ROLE) or self._contact_sources.get(id(c))
        return c, src

    def _write_contact(self, fn, done_msg) -> None:
        def finished(result) -> None:
            msg = done_msg(result) if callable(done_msg) else done_msg
            self.say(msg)
            self._load_contacts()

        self.say("Guardando…")
        self._run(fn, finished)

    def _selected_book_source(self) -> BookSource | None:
        data = self.book_combo.currentData()
        return data if isinstance(data, BookSource) else None

    def _pick_book(self, title: str) -> BookSource | None:
        selected = self._selected_book_source()
        if selected is not None:
            return selected
        if len(self.books) == 1:
            return self.books[0]
        if not self.books:
            return None
        names = [s.display_name for s in self.books]
        name, ok = QInputDialog.getItem(self, title, "&Libreta de destino:", names, 0, False)
        return self.books[names.index(name)] if ok else None

    def new_contact(self) -> None:
        if self.books:
            dlg = ContactDialog(
                self,
                books=[(s.display_name, s) for s in self.books],
                current_book=self._selected_book_source(),
            )
            if not dlg.exec():
                return
            c = dlg.contact()
            target = dlg.selected_book()
            if target is ALL_BOOKS:
                targets = list(self.books)

                def save_all() -> tuple[int, list[str]]:
                    ok = 0
                    errors: list[str] = []
                    for s in targets:
                        try:
                            s.client.save_contact(s.book.url, replace(c))
                            ok += 1
                        except DavError as e:
                            errors.append(f"{s.display_name}: {e}")
                    if errors and ok == 0:
                        raise DavError("; ".join(errors))
                    return ok, errors

                def msg_all(res: tuple[int, list[str]]) -> str:
                    ok, errors = res
                    base = f"Contacto {c.name} creado en {ok} libreta{'s' if ok != 1 else ''}."
                    if errors:
                        text = f"{base} Falló en: {'; '.join(errors)}"
                        QMessageBox.warning(self, "Guardado parcial", text)
                        return text
                    return base

                self._write_contact(save_all, msg_all)
                return

            if isinstance(target, BookSource):
                self._write_contact(
                    lambda: target.client.save_contact(target.book.url, c),
                    f"Contacto {c.name} creado.",
                )
            return

        client, book = self.client, self.book_combo.currentData()
        if client is None or not book:
            QMessageBox.information(self, "CCAccess", "Conecta primero con una libreta de direcciones.")
            return
        dlg = ContactDialog(self)
        if dlg.exec():
            c = dlg.contact()
            self._write_contact(lambda: client.save_contact(book, c), f"Contacto {c.name} creado.")

    def edit_contact(self) -> None:
        current, src = self._current_contact_with_source()
        if current is None:
            return
        client = src.client if src is not None else self.client
        book_url = src.book.url if src is not None else self.book_combo.currentData()
        if client is None:
            return
        dlg = ContactDialog(self, current)
        if dlg.exec():
            c = dlg.contact()
            self._write_contact(lambda: client.save_contact(book_url, c), f"Contacto {c.name} guardado.")

    def delete_contact(self) -> None:
        current, src = self._current_contact_with_source()
        if current is None:
            return
        client = src.client if src is not None else self.client
        if client is None:
            return
        if confirm(self, "Eliminar contacto", f"¿Eliminar a {current.name} del servidor? No se puede deshacer.", "&Eliminar"):
            self._write_contact(lambda: client.delete_contact(current), f"Contacto {current.name} eliminado.")

    # --- importar y exportar -----------------------------------------------
    def import_items(self) -> None:
        (self.import_contacts if self.tabs.currentIndex() == 0 else self.calendar_tab.import_events)()

    def export_items(self) -> None:
        (self.export_contacts if self.tabs.currentIndex() == 0 else self.calendar_tab.export_events)()

    def import_contacts(self) -> None:
        if self.books:
            src = self._pick_book("Importar contactos")
            if src is None:
                return
            client, book, book_name = src.client, src.book.url, src.display_name
        else:
            client, book = self.client, self.book_combo.currentData()
            book_name = self.book_combo.currentText()
            if client is None or not book:
                QMessageBox.information(self, "CCAccess", "Conecta primero con una libreta de direcciones.")
                return
        path, _ = QFileDialog.getOpenFileName(
            self, "Importar contactos", "", "Contactos vCard (*.vcf);;Todos los archivos (*)"
        )
        if not path:
            return
        try:
            items, bad = exchange.split_vcards(exchange.read_text(path))
        except OSError as e:
            QMessageBox.warning(self, "CCAccess", f"No se pudo leer el archivo: {e}")
            return
        if not items:
            QMessageBox.warning(self, "CCAccess", "No se encontró ningún contacto válido en el archivo.")
            return
        if not confirm(
            self,
            "Importar contactos",
            f"Se van a añadir {len(items)} contactos a la libreta {book_name}. "
            "Los que ya existan se omitirán. ¿Continuar?",
            "&Importar",
        ):
            return
        self.say(f"Importando {len(items)} contactos…")

        def done(result) -> None:
            report_import(self, self.say, result, "contacto", "contactos")
            self._load_contacts()

        self._run(lambda: exchange.import_contacts(client, book, items, bad), done)

    def export_contacts(self) -> None:
        if not self.contacts:
            self.say("No hay contactos que exportar.")
            return
        item = self.list.currentItem()
        current = item.data(CONTACT_ROLE) if item else None
        contacts = self.contacts
        showing_all = self.book_combo.currentData() is None and len(self.books) > 1
        if current is not None:
            choice = ask_choice(
                self,
                "Exportar contactos",
                "¿Qué quieres exportar?",
                [
                    ("&Contacto seleccionado", "one"),
                    ("&Todas las libretas" if showing_all else "&Toda la libreta", "all"),
                ],
            )
            if choice is None:
                return
            if choice == "one":
                contacts = [current]
        stem = exchange.file_stem(current.name, "contacto") if len(contacts) == 1 else "contactos"
        path, _ = QFileDialog.getSaveFileName(self, "Exportar contactos", f"{stem}.vcf", "Contactos vCard (*.vcf)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(exchange.join_vcards([c.raw for c in contacts if c.raw]))
        except OSError as e:
            QMessageBox.warning(self, "CCAccess", f"No se pudo guardar el archivo: {e}")
            return
        self.say(f"{len(contacts)} contacto{'s' if len(contacts) != 1 else ''} exportado{'s' if len(contacts) != 1 else ''} a {path}.")

    # --- contactos --------------------------------------------------------
    def _load_contacts(self) -> None:
        if self.book_combo.currentIndex() < 0:
            return
        data = self.book_combo.currentData()
        if data is None and self.books:
            targets = list(self.books)
        elif isinstance(data, BookSource):
            targets = [data]
        elif isinstance(data, str) and data and self.client is not None:
            client = self.client
            self.say("Cargando contactos…")
            self._run(lambda: client.fetch_contacts(data), self._on_contacts)
            return
        else:
            return

        self.say("Cargando contactos…")

        def work() -> tuple[list[Contact], dict[int, BookSource], list[str]]:
            contacts: list[Contact] = []
            sources: dict[int, BookSource] = {}
            errors: list[str] = []
            for s in targets:
                try:
                    fetched = s.client.fetch_contacts(s.book.url)
                except DavError as e:
                    if len(targets) == 1:
                        raise
                    errors.append(f"{s.display_name}: {e}")
                    continue
                for c in fetched:
                    sources[id(c)] = s
                contacts += fetched
            if errors and not contacts and len(errors) == len(targets):
                raise DavError("; ".join(errors))
            contacts.sort(key=lambda c: c.name.casefold())
            return contacts, sources, errors

        self._run(work, self._on_contacts)

    def _on_contacts(self, payload) -> None:
        if isinstance(payload, tuple):
            contacts, sources, errors = payload
        else:
            contacts, sources, errors = payload, {}, []
        self.contacts = contacts
        self._contact_sources = sources
        self._refresh_list()
        msg = f"{len(contacts)} contactos cargados." if contacts else "Esta libreta no tiene contactos."
        if errors:
            msg += f" Error al cargar: {'; '.join(errors)}"
        self.say(msg)
        if self.list.count():
            self.list.setFocus()

    def _refresh_list(self) -> None:
        q = fold(self.search.text().strip())
        showing_all = self.book_combo.currentData() is None and len(self.books) > 1
        self.list.clear()
        for c in self.contacts:
            src = self._contact_sources.get(id(c))
            extra = src.display_name if (showing_all and src is not None) else ""
            hay = fold(" ".join([c.name, c.org, *c.emails, *c.phones, extra]))
            if q in hay:
                label = f"{c.name} ({src.display_name})" if (showing_all and src is not None) else c.name
                item = QListWidgetItem(label)
                item.setData(CONTACT_ROLE, c)
                if src is not None:
                    item.setData(BOOK_SOURCE_ROLE, src)
                self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)
        else:
            self.detail.clear()
        if q:
            announce(self.list, f"{self.list.count()} resultados")

    def _show_detail(self, item: QListWidgetItem | None) -> None:
        if item is None:
            self.detail.clear()
            return
        c: Contact = item.data(CONTACT_ROLE)
        src = item.data(BOOK_SOURCE_ROLE) or self._contact_sources.get(id(c))
        lines = describe_vcard(c.raw) if c.raw else []
        if not lines:
            lines = [f"Nombre: {c.name}"]
            if c.org:
                lines.append(f"Organización: {c.org}")
            lines += [f"Teléfono: {p}" for p in c.phones]
            lines += [f"Correo: {e}" for e in c.emails]
            if c.note:
                lines.append(f"Nota: {c.note}")
        if src is not None and (len(self.books) > 1 or len(self.accounts) > 1):
            lines.append(f"Libreta: {src.display_name}")
        self.detail.setPlainText("\n".join(lines))
