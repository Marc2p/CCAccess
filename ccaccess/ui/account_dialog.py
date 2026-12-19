import threading

from PySide6.QtCore import QObject, QThread, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ccaccess import exchange
from ccaccess.carddav import DavError
from ccaccess.google_auth import (
    authorize_interactive,
    default_oauth_client,
    has_default_oauth_client,
    parse_client_secrets_json,
)
from ccaccess.ui.account_store import Account, PROVIDER_DAV, PROVIDER_GOOGLE
from ccaccess.ui.announce import announce
from ccaccess.ui.dialogs import EnterButton


class _AuthWorker(QObject):
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    @Slot()
    def run(self):
        try:
            self.done.emit(self.fn())
        except DavError as e:
            self.failed.emit(str(e))
        except Exception as e:  # noqa: BLE001
            self.failed.emit(f"Error inesperado: {e}")


class AccountDialog(QDialog):
    _invoke = Signal(object, object)

    def __init__(self, parent=None, account: Account | None = None):
        super().__init__(parent)
        self._invoke.connect(self._do_invoke)
        self.setWindowTitle("Cuenta del servidor")
        self.setMinimumWidth(520)

        self._google_refresh_token = (
            account.oauth_refresh_token if account and account.provider == PROVIDER_GOOGLE else ""
        )
        self._google_email = (
            account.username if account and account.provider == PROVIDER_GOOGLE else ""
        )
        self._token_client_id = (
            account.oauth_client_id if account and account.provider == PROVIDER_GOOGLE else ""
        )
        self._token_client_secret = (
            account.oauth_client_secret if account and account.provider == PROVIDER_GOOGLE else ""
        )
        self._auth_cancel: threading.Event | None = None
        self._auth_job: tuple[QThread, _AuthWorker] | None = None

        self.provider = QComboBox()
        self.provider.addItem("Servidor CardDAV/CalDAV", PROVIDER_DAV)
        self.provider.addItem("Cuenta de Google", PROVIDER_GOOGLE)
        provider_form = QFormLayout()
        prov_lab = QLabel("&Tipo de cuenta:")
        prov_lab.setBuddy(self.provider)
        provider_form.addRow(prov_lab, self.provider)

        # --- Página CardDAV/CalDAV ------------------------------------------
        dav_page = QWidget()
        intro = QLabel("Datos de tu servidor CardDAV/CalDAV, como Nextcloud, Radicale o iCloud.")
        intro.setWordWrap(True)

        # Sin placeholders: Qt los expone como descripción y NVDA los repetiría.
        # Cada ayuda va una sola vez, como descripción accesible del campo.
        is_dav = account is not None and account.provider != PROVIDER_GOOGLE
        self.url = QLineEdit(account.url if is_dav else "")
        self.url.setAccessibleDescription(
            "Por ejemplo https://ejemplo.com/remote.php/dav. En iCloud, https://contacts.icloud.com"
        )
        self.caldav_url = QLineEdit(account.caldav_url if is_dav else "")
        self.caldav_url.setAccessibleDescription(
            "Déjala vacía para deducirla de la anterior. En iCloud, https://caldav.icloud.com"
        )
        self.user = QLineEdit(account.username if is_dav else "")
        self.password = QLineEdit(account.password if is_dav else "")
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setAccessibleDescription("En iCloud, una contraseña específica de app")

        form = QFormLayout()
        for label, widget in (
            ("&URL del servidor:", self.url),
            ("URL de c&alendarios (opcional):", self.caldav_url),
            ("&Usuario:", self.user),
            ("&Contraseña:", self.password),
        ):
            lab = QLabel(label)
            lab.setBuddy(widget)
            form.addRow(lab, widget)

        dav_lay = QVBoxLayout(dav_page)
        dav_lay.setContentsMargins(0, 0, 0, 0)
        dav_lay.addWidget(intro)
        dav_lay.addLayout(form)

        # --- Página Google (OAuth 2.0) --------------------------------------
        google_page = QWidget()
        g_intro = QLabel(
            "Inicia sesión con Google en tu navegador mediante OAuth 2.0. "
            "CCAccess no guarda tu contraseña; solo guarda la autorización en el llavero del sistema."
        )
        g_intro.setWordWrap(True)

        self.google_status = QLabel("")
        self.google_status.setWordWrap(True)

        self._has_default_client = has_default_oauth_client()
        saved_cid = account.oauth_client_id if account and account.provider == PROVIDER_GOOGLE else ""
        saved_secret = (
            account.oauth_client_secret if account and account.provider == PROVIDER_GOOGLE else ""
        )

        self.use_custom_oauth = QCheckBox("Usar credenciales &propias de Google Cloud")
        self.use_custom_oauth.setChecked(bool(saved_cid) or not self._has_default_client)
        self.use_custom_oauth.setVisible(self._has_default_client)
        self.use_custom_oauth.toggled.connect(self._sync_google_fields)

        self.oauth_box = QWidget()
        self.btn_load_json = EnterButton("Cargar archivo &JSON de Google…")
        self.btn_load_json.clicked.connect(self._load_google_json)

        self.google_client_id = QLineEdit(saved_cid)
        self.google_client_id.setAccessibleDescription(
            "ID de cliente OAuth de tipo Aplicación de escritorio creado en Google Cloud Console"
        )
        self.google_client_secret = QLineEdit(saved_secret)
        self.google_client_secret.setEchoMode(QLineEdit.EchoMode.Password)
        self.google_client_secret.setAccessibleDescription(
            "Secreto del cliente OAuth asociado al ID de cliente de Google Cloud"
        )

        oauth_form = QFormLayout()
        for label, widget in (
            ("&ID de cliente (Client ID):", self.google_client_id),
            ("&Secreto de cliente (Client Secret):", self.google_client_secret),
        ):
            lab = QLabel(label)
            lab.setBuddy(widget)
            oauth_form.addRow(lab, widget)

        oauth_lay = QVBoxLayout(self.oauth_box)
        oauth_lay.setContentsMargins(0, 0, 0, 0)
        oauth_lay.addWidget(self.btn_load_json)
        oauth_lay.addLayout(oauth_form)

        self.btn_google_cancel = EnterButton("Detener &espera")
        self.btn_google_cancel.clicked.connect(self._cancel_google_auth)
        self.btn_google_cancel.hide()

        g_lay = QVBoxLayout(google_page)
        g_lay.setContentsMargins(0, 0, 0, 0)
        g_lay.addWidget(g_intro)
        g_lay.addWidget(self.google_status)
        g_lay.addWidget(self.use_custom_oauth)
        g_lay.addWidget(self.oauth_box)
        g_lay.addWidget(self.btn_google_cancel)
        g_lay.addStretch(1)

        self.stack = QStackedWidget()
        self.stack.addWidget(dav_page)
        self.stack.addWidget(google_page)

        # Oculto hasta que hay un error, para que no sea una etiqueta vacía más.
        self.error = QLabel("")
        self.error.setWordWrap(True)
        self.error.hide()

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("&Conectar")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Ca&ncelar")
        self.buttons.accepted.connect(self._validate)
        self.buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(provider_form)
        layout.addWidget(self.stack)
        layout.addWidget(self.error)
        layout.addWidget(self.buttons)

        self.provider.currentIndexChanged.connect(self._on_provider_changed)
        self.google_client_id.textChanged.connect(self._on_google_client_changed)
        self.google_client_secret.textChanged.connect(self._on_google_client_changed)
        if account and account.provider == PROVIDER_GOOGLE:
            self.provider.setCurrentIndex(1)
        self._on_provider_changed()
        self._sync_google_fields()

        self.setTabOrder(self.provider, self.url)
        self.setTabOrder(self.url, self.caldav_url)
        self.setTabOrder(self.caldav_url, self.user)
        self.setTabOrder(self.user, self.password)
        self.setTabOrder(self.use_custom_oauth, self.btn_load_json)
        self.setTabOrder(self.btn_load_json, self.google_client_id)
        self.setTabOrder(self.google_client_id, self.google_client_secret)
        self.setTabOrder(self.google_client_secret, self.btn_google_cancel)

    @Slot(object, object)
    def _do_invoke(self, fn, arg) -> None:
        fn(arg)

    def _is_google(self) -> bool:
        return self.provider.currentData() == PROVIDER_GOOGLE

    def _on_provider_changed(self) -> None:
        self.stack.setCurrentIndex(1 if self._is_google() else 0)
        self.error.hide()
        self._update_google_status()

    def _sync_google_fields(self) -> None:
        show_custom = (not self._has_default_client) or self.use_custom_oauth.isChecked()
        self.oauth_box.setVisible(show_custom)
        self._update_google_status()

    def _has_valid_google_token(self) -> bool:
        if not self._google_refresh_token:
            return False
        cid, secret = self._effective_oauth_client()
        if self._token_client_id and cid != self._token_client_id:
            return False
        if self._token_client_secret and secret != self._token_client_secret:
            return False
        return True

    def _on_google_client_changed(self) -> None:
        self._update_google_status()

    def _update_google_status(self) -> None:
        ok_btn = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        if not self._is_google():
            ok_btn.setText("&Conectar")
            return
        authorized = self._has_valid_google_token()
        if authorized:
            who = f" como {self._google_email}" if self._google_email else ""
            self.google_status.setText(f"Estado: cuenta de Google autorizada{who}.")
            ok_btn.setText("Volver a &autorizar…")
        else:
            self.google_status.setText("Pulsa Conectar para autorizar tu cuenta de Google en el navegador.")
            ok_btn.setText("&Conectar")

    def _effective_oauth_client(self) -> tuple[str, str]:
        if (not self._has_default_client) or self.use_custom_oauth.isChecked():
            return self.google_client_id.text().strip(), self.google_client_secret.text().strip()
        return default_oauth_client()

    def _load_google_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Seleccionar credenciales de Google Cloud",
            "",
            "Credenciales JSON (*.json);;Todos los archivos (*)",
        )
        if not path:
            return
        try:
            cid, secret = parse_client_secrets_json(exchange.read_text(path))
        except (OSError, DavError) as e:
            self._fail(str(e), self.btn_load_json)
            return
        self.google_client_id.setText(cid)
        self.google_client_secret.setText(secret)
        if cid != self._token_client_id:
            self._google_refresh_token = ""
        self._update_google_status()
        self.error.hide()
        announce(self.google_client_id, "Credenciales de Google cargadas.")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setFocus()

    def _set_auth_busy(self, busy: bool) -> None:
        self.provider.setEnabled(not busy)
        self.use_custom_oauth.setEnabled(not busy)
        self.btn_load_json.setEnabled(not busy)
        self.google_client_id.setEnabled(not busy)
        self.google_client_secret.setEnabled(not busy)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not busy)
        self.btn_google_cancel.setVisible(busy)
        if busy:
            self.btn_google_cancel.setFocus()

    def _start_google_auth(self) -> None:
        cid, secret = self._effective_oauth_client()
        if not cid:
            self._fail(
                "Introduce el ID de cliente de Google o carga el archivo JSON de Google Cloud.",
                self.google_client_id,
            )
            return
        self.error.hide()
        self._set_auth_busy(True)
        msg = "Se ha abierto el navegador para iniciar sesión en Google. Completa la autorización y vuelve aquí."
        self.google_status.setText(msg)
        announce(self.google_status, msg)

        cancel = threading.Event()
        self._auth_cancel = cancel

        def work():
            return authorize_interactive(cid, secret, cancel_event=cancel)

        thread = QThread(self)
        worker = _AuthWorker(work)
        worker.moveToThread(thread)
        job = (thread, worker)
        self._auth_job = job
        thread.started.connect(worker.run)
        worker.done.connect(lambda tok: self._invoke.emit(self._on_google_auth_done, tok))
        worker.failed.connect(lambda err: self._invoke.emit(self._on_google_auth_failed, err))
        worker.done.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(lambda: self._invoke.emit(self._clear_auth_job, job))
        thread.start()

    def _clear_auth_job(self, job) -> None:
        if self._auth_job is job:
            self._auth_job = None
            self._auth_cancel = None

    def _cancel_google_auth(self) -> None:
        if self._auth_cancel is not None:
            self._auth_cancel.set()

    def _on_google_auth_done(self, tokens) -> None:
        self._set_auth_busy(False)
        self._google_refresh_token = tokens.refresh_token
        self._token_client_id, self._token_client_secret = self._effective_oauth_client()
        if tokens.email:
            self._google_email = tokens.email
        self._update_google_status()
        announce(self.google_status, self.google_status.text())
        self.accept()

    def _on_google_auth_failed(self, msg: str) -> None:
        was_cancelled = self._auth_cancel is not None and self._auth_cancel.is_set()
        self._set_auth_busy(False)
        self._update_google_status()
        ok_btn = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        if was_cancelled:
            announce(self.google_status, "Inicio de sesión con Google cancelado.")
            ok_btn.setFocus()
            return
        self._fail(msg, ok_btn)

    def _stop_auth_thread(self) -> None:
        if self._auth_cancel is not None:
            self._auth_cancel.set()
        if self._auth_job is not None:
            thread, _worker = self._auth_job
            thread.quit()
            thread.wait(2000)

    def reject(self) -> None:
        self._stop_auth_thread()
        super().reject()

    def _validate(self) -> None:
        if self._is_google():
            cid, _secret = self._effective_oauth_client()
            if not cid:
                self._fail(
                    "Falta el ID de cliente (Client ID) de Google.",
                    self.google_client_id,
                )
            else:
                self._start_google_auth()
            return

        url = self.url.text().strip()
        if not url.lower().startswith(("http://", "https://")):
            self._fail("La URL debe empezar por http:// o https://.", self.url)
        elif self.caldav_url.text().strip() and not self.caldav_url.text().strip().lower().startswith(
            ("http://", "https://")
        ):
            self._fail("La URL de calendarios debe empezar por http:// o https://.", self.caldav_url)
        elif not self.user.text().strip():
            self._fail("Falta el usuario.", self.user)
        elif not self.password.text():
            self._fail("Falta la contraseña.", self.password)
        else:
            self.accept()

    def _fail(self, msg: str, widget) -> None:
        self.error.setText(f"Error: {msg}")
        self.error.show()
        QMessageBox.warning(self, "Datos incompletos", msg)
        widget.setFocus()

    def account(self) -> Account:
        if self._is_google():
            use_custom = (not self._has_default_client) or self.use_custom_oauth.isChecked()
            return Account(
                username=self._google_email,
                provider=PROVIDER_GOOGLE,
                oauth_client_id=self.google_client_id.text().strip() if use_custom else "",
                oauth_client_secret=self.google_client_secret.text().strip() if use_custom else "",
                oauth_refresh_token=self._google_refresh_token,
            )
        return Account(
            self.url.text().strip(),
            self.user.text().strip(),
            self.password.text(),
            self.caldav_url.text().strip(),
        )
