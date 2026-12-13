"""Vorgabe-Kategorien einer neuen Installation. Danach gehören sie den Benutzern: umbenennen, löschen, ergänzen."""
from . import config, i18n

# Je Sprache dieselbe Ordnung: (Gruppe, [Kategorien])
CATEGORIES = {
    "de": [
        ("Wohnen", ["Miete oder Hypothek", "Nebenkosten und Energie", "Einrichtung", "Unterhalt und Reparaturen"]),
        ("Haushalt", ["Lebensmittel", "Drogerie", "Haushaltwaren"]),
        ("Essen auswärts", ["Restaurant", "Take-away und Kantine"]),
        ("Mobilität", ["Auto", "Treibstoff", "Öffentlicher Verkehr"]),
        ("Gesundheit", ["Krankenkasse", "Arzt und Apotheke"]),
        ("Versicherungen", []),
        ("Freizeit", ["Hobby und Sport", "Kultur und Ausgang", "Ferien und Reisen"]),
        ("Einkäufe", ["Kleidung", "Elektronik", "Geschenke"]),
        ("Kommunikation und Medien", ["Telefon und Internet", "Abos"]),
        ("Kinder und Bildung", []),
        ("Steuern und Gebühren", ["Steuern", "Bankgebühren"]),
        ("Einkommen", ["Lohn", "Nebeneinkünfte", "Privatverkäufe", "Zinsen und Dividenden"]),
        ("Sonstiges", []),
    ],
    "it": [
        ("Abitazione", ["Affitto o ipoteca", "Spese accessorie ed energia", "Arredamento", "Manutenzione e riparazioni"]),
        ("Casa", ["Alimentari", "Drogheria", "Articoli per la casa"]),
        ("Mangiare fuori", ["Ristorante", "Take-away e mensa"]),
        ("Mobilità", ["Auto", "Carburante", "Trasporti pubblici"]),
        ("Salute", ["Cassa malati", "Medico e farmacia"]),
        ("Assicurazioni", []),
        ("Tempo libero", ["Hobby e sport", "Cultura e uscite", "Vacanze e viaggi"]),
        ("Acquisti", ["Abbigliamento", "Elettronica", "Regali"]),
        ("Comunicazione e media", ["Telefono e internet", "Abbonamenti"]),
        ("Figli e formazione", []),
        ("Imposte e tasse", ["Imposte", "Spese bancarie"]),
        ("Entrate", ["Stipendio", "Entrate accessorie", "Vendite private", "Interessi e dividendi"]),
        ("Altro", []),
    ],
    "fr": [
        ("Logement", ["Loyer ou hypothèque", "Charges et énergie", "Ameublement", "Entretien et réparations"]),
        ("Ménage", ["Alimentation", "Droguerie", "Articles ménagers"]),
        ("Repas à l’extérieur", ["Restaurant", "À l’emporter et cantine"]),
        ("Mobilité", ["Voiture", "Carburant", "Transports publics"]),
        ("Santé", ["Caisse maladie", "Médecin et pharmacie"]),
        ("Assurances", []),
        ("Loisirs", ["Hobbys et sport", "Culture et sorties", "Vacances et voyages"]),
        ("Achats", ["Vêtements", "Électronique", "Cadeaux"]),
        ("Communication et médias", ["Téléphone et internet", "Abonnements"]),
        ("Enfants et formation", []),
        ("Impôts et taxes", ["Impôts", "Frais bancaires"]),
        ("Revenus", ["Salaire", "Revenus accessoires", "Ventes privées", "Intérêts et dividendes"]),
        ("Divers", []),
    ],
    "en": [
        ("Housing", ["Rent or mortgage", "Utilities and energy", "Furnishings", "Maintenance and repairs"]),
        ("Household", ["Groceries", "Drugstore", "Household goods"]),
        ("Eating out", ["Restaurant", "Takeaway and canteen"]),
        ("Mobility", ["Car", "Fuel", "Public transport"]),
        ("Health", ["Health insurance", "Doctor and pharmacy"]),
        ("Insurance", []),
        ("Leisure", ["Hobbies and sport", "Culture and going out", "Holidays and travel"]),
        ("Shopping", ["Clothing", "Electronics", "Gifts"]),
        ("Communication and media", ["Phone and internet", "Subscriptions"]),
        ("Children and education", []),
        ("Taxes and fees", ["Taxes", "Bank fees"]),
        ("Income", ["Salary", "Side income", "Private sales", "Interest and dividends"]),
        ("Other", []),
    ],
}


# Name des ersten Mandanten: Ihm gehört, was es vor den Mandanten schon gab. Er lässt sich umbenennen.
TENANT = {"de": "Familie", "it": "Famiglia", "fr": "Famille", "en": "Family"}


def tenant_name(lang=None):
    return TENANT.get(lang or config.DEFAULT_LANG) or TENANT[i18n.FALLBACK]


# Name eines Mandanten, der beim Datenbank-Schritt 26 aus privaten Konten entsteht: «Anna privat», «Anna, Ben privat»
PRIVATE = {"de": "{} privat", "it": "{} privato", "fr": "{} privé", "en": "{} private"}
NOBODY = {"de": "Ohne Personen", "it": "Senza persone", "fr": "Sans personnes", "en": "Nobody"}


def private_tenant_name(names, lang=None):
    lang = lang if lang in PRIVATE else config.DEFAULT_LANG if config.DEFAULT_LANG in PRIVATE else i18n.FALLBACK
    return PRIVATE[lang].format(", ".join(names) or NOBODY[lang])[:60]


def default_categories(conn, lang=None):
    """Die Vorgabe-Kategorien beim Datenbank-Schritt 3 – aus der Zeit vor den Mandanten; Schritt 25 gibt sie dem
    ersten. Für einen neuen Mandanten: ``tenant_categories``."""
    lang = lang or config.DEFAULT_LANG
    groups = CATEGORIES.get(lang) or CATEGORIES[i18n.FALLBACK]
    for position, (group, children) in enumerate(groups):
        cur = conn.execute("INSERT INTO categories (name, sort) VALUES (?,?)", (group, position))
        for child_position, child in enumerate(children):
            conn.execute("INSERT INTO categories (parent_id, name, sort) VALUES (?,?,?)",
                         (cur.lastrowid, child, child_position))


def tenant_categories(conn, tenant_id, lang=None):
    """Legt die Vorgabe-Kategorien für einen Mandanten an. Gibt die Nummer der Kategorie «Steuern» zurück."""
    lang = lang or config.DEFAULT_LANG
    groups = CATEGORIES.get(lang) or CATEGORIES[i18n.FALLBACK]
    tax = None
    for position, (group, children) in enumerate(groups):
        cur = conn.execute("INSERT INTO categories (tenant_id, name, sort) VALUES (?,?,?)", (tenant_id, group, position))
        for child_position, child in enumerate(children):
            child_id = conn.execute("INSERT INTO categories (tenant_id, parent_id, name, sort) VALUES (?,?,?,?)",
                                    (tenant_id, cur.lastrowid, child, child_position)).lastrowid
            if position == 10 and child_position == 0:      # «Steuern» in jeder Sprache
                tax = child_id
    return tax
