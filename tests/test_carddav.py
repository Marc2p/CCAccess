from ccaccess.carddav import parse_vcard

VCARD = """BEGIN:VCARD
VERSION:3.0
UID:abc-1
FN:Ana Pérez
ORG:Acme;Ventas
TEL;TYPE=CELL:+34 600 000 000
EMAIL:ana@example.com
NOTE:Hola
END:VCARD
"""


def test_parse_full():
    c = parse_vcard("/a.vcf", VCARD)
    assert c.name == "Ana Pérez"
    assert c.emails == ["ana@example.com"]
    assert c.phones == ["+34 600 000 000"]
    assert c.org == "Acme Ventas"
    assert c.uid == "abc-1"


def test_parse_no_name_falls_back_to_email():
    c = parse_vcard("/b.vcf", "BEGIN:VCARD\nVERSION:3.0\nFN:\nEMAIL:x@y.z\nEND:VCARD\n")
    assert c.name == "x@y.z"


def test_parse_garbage():
    assert parse_vcard("/c.vcf", "no es vcard") is None


def test_build_new_and_roundtrip():
    from ccaccess.carddav import Contact, build_vcard

    c = Contact("", "", "Luis García", ["l@x.com"], ["111", "222"], "Acme", "nota")
    text = build_vcard(c, "uid-9")
    back = parse_vcard("/l.vcf", text)
    assert back.name == "Luis García"
    assert back.phones == ["111", "222"]
    assert back.emails == ["l@x.com"]
    assert back.org == "Acme" and back.note == "nota"
    assert back.uid == "uid-9"
    assert "N:García;Luis" in text.replace("\r", "") or "N:García;Luis;;;" in text.replace("\r", "")


def test_update_preserves_unknown_fields_and_params():
    from ccaccess.carddav import build_vcard

    raw = (
        "BEGIN:VCARD\nVERSION:3.0\nUID:u1\nFN:Ana Pérez\nN:Pérez;Ana;;;\n"
        "TEL;TYPE=CELL:111\nTEL:222\nBDAY:1990-01-02\nX-CUSTOM:hola\nEND:VCARD\n"
    )
    c = parse_vcard("/a.vcf", raw)
    c.phones = ["111", "333"]  # quita 222, añade 333
    c.org = "Nueva"
    text = build_vcard(c, "u1").replace("\r", "")
    assert "BDAY:1990-01-02" in text
    assert "X-CUSTOM:hola" in text
    assert "TYPE=CELL" in text and "222" not in text and "333" in text
    assert "N:Pérez;Ana" in text  # el nombre no cambió: N intacto


def test_describe_vcard_shows_everything():
    from ccaccess.carddav import describe_vcard

    raw = (
        "BEGIN:VCARD\nVERSION:3.0\nUID:u\nFN:Ana Pérez\nN:Pérez;Ana;;;\nORG:Acme;Ventas\n"
        "TITLE:Jefa\nTEL;TYPE=CELL:+34 600\nEMAIL;TYPE=WORK:a@b.c\n"
        "ADR;TYPE=HOME:;;Calle 1;Madrid;;28001;España\nBDAY:1990-05-01\n"
        "URL:https://x.es\nX-CUSTOM:hola\nPHOTO;ENCODING=b:AAAA\nNOTE:Hola\nEND:VCARD\n"
    )
    lines = describe_vcard(raw)
    assert "Nombre: Ana Pérez" in lines
    assert "Cargo: Jefa" in lines
    assert "Teléfono (cell): +34 600" in lines
    assert "Correo (work): a@b.c" in lines
    assert any(l.startswith("Dirección (home):") and "Madrid" in l and "Calle 1" in l for l in lines)
    assert "Cumpleaños: 1990-05-01" in lines
    assert "Custom: hola" in lines
    assert "Foto: sí" in lines
    assert not any("UID" in l or "VERSION" in l for l in lines)


def test_describe_vcard_hides_icloud_internal_and_base64_blobs_but_keeps_raw():
    from ccaccess.carddav import build_vcard, describe_vcard

    raw = (
        "BEGIN:VCARD\nVERSION:3.0\nUID:ic1\nFN:Ana iCloud\n"
        "X-ADDRESSING-GRAMMAR:S/B1wmASTSwywPIjWksd8/eo6waWUqwHKMlI2aI48kDMtN3eR5zHo8ObPmsOmu7XXd5=\n"
        "item1.EMAIL;TYPE=INTERNET:ana@gmail.com\n"
        "item1.X-ABLABEL:Gmail\n"
        "item2.URL:https://ana.example/perfil\n"
        "item2.X-ABLABEL:_$!<HomePage>!$_\n"
        "TEL;TYPE=CELL:+34 600 000 000\n"
        "VND-63-SENSITIVE-CONTENT-CONFIG:YnBsaXN0MDDUAQIDBAUGBwpYJHZlcnNpb25Z\n"
        "X-VND-63-SENSITIVE-CONTENT-CONFIG:YnBsaXN0MDDUAQIDBAUGBwpYJHZlcnNpb25Z\n"
        "X-SHARED-PHOTO-DISPLAY-PREF:AUTOUPDATE\n"
        "X-IMAGETYPE:PHOTO\n"
        "X-IMAGEHASH:Vn9mtCVgnlqujNTXvCkKeg==\n"
        "X-UNKNOWN-BLOB:Q2FtcG8gYmluYXJpbyBkZSBwcnVlYmEgY29uIG11Y2hvcyBjYXJhY3RlcmVzIDEyMzQ1Njc4OTA=\n"
        "X-CUSTOM:Valor legible\n"
        "PHOTO;ENCODING=b:AAAA\n"
        "END:VCARD\n"
    )
    lines = describe_vcard(raw)
    joined = "\n".join(lines)
    assert "Nombre: Ana iCloud" in lines
    assert "Correo (internet, Gmail): ana@gmail.com" in lines
    assert "Web (HomePage): https://ana.example/perfil" in lines
    assert "Custom: Valor legible" in lines
    assert "Foto: sí" in lines
    # Ningún campo técnico ni blob base64 debe aparecer en los detalles
    for noise in (
        "Addressing grammar", "Ablabel", "Vnd-63", "Vnd 63", "Shared photo",
        "Imagetype", "Imagehash", "Unknown blob", "YnBsaXN0", "S/B1wm",
    ):
        assert noise not in joined

    # Al guardar, el vCard conserva intactos los metadatos de iCloud
    c = parse_vcard("/ic1.vcf", raw)
    c.note = "Editado"
    saved = build_vcard(c, "ic1")
    assert "X-ADDRESSING-GRAMMAR" in saved
    assert "VND-63-SENSITIVE-CONTENT-CONFIG" in saved
    assert "X-IMAGEHASH" in saved


def test_parse_vcard_ignores_carddav_groups_but_keeps_organizations():
    apple_group = (
        "BEGIN:VCARD\nVERSION:3.0\nUID:g1\nFN:Familia\n"
        "X-ADDRESSBOOKSERVER-KIND:group\n"
        "X-ADDRESSBOOKSERVER-MEMBER:urn:uuid:5951F291-B06A-4869-8F3E-5F58D844F1C2\n"
        "END:VCARD\n"
    )
    rfc_group = "BEGIN:VCARD\nVERSION:4.0\nUID:g2\nFN:Amigos\nKIND:group\nEND:VCARD\n"
    org_contact = "BEGIN:VCARD\nVERSION:4.0\nUID:o1\nFN:Acme S.L.\nKIND:org\nEND:VCARD\n"
    assert parse_vcard("/g1.vcf", apple_group) is None
    assert parse_vcard("/g2.vcf", rfc_group) is None
    org = parse_vcard("/o1.vcf", org_contact)
    assert org is not None and org.name == "Acme S.L."
