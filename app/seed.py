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


def default_categories(conn, lang=None):
    lang = lang or config.DEFAULT_LANG
    groups = CATEGORIES.get(lang) or CATEGORIES[i18n.FALLBACK]
    for position, (group, children) in enumerate(groups):
        cur = conn.execute("INSERT INTO categories (name, sort) VALUES (?,?)", (group, position))
        for child_position, child in enumerate(children):
            conn.execute("INSERT INTO categories (parent_id, name, sort) VALUES (?,?,?)",
                         (cur.lastrowid, child, child_position))
