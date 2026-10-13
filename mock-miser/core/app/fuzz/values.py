"""Plausible random values for CFM fields, by semantic class."""
import random
from datetime import date, timedelta

FIRST = ["MARIA", "JAMES", "LINDA", "ROBERT", "ANH", "DEVON", "PRIYA", "KWAME", "SOFIA", "LIAM", "YUKI", "OMAR",
         "GRACE", "MATEO", "CHLOE", "IBRAHIM", "NORA", "ELIJAH", "FATIMA", "HUGO", "ZOE", "TARIQ", "IRIS", "BEN"]
LAST = ["SMITH", "NGUYEN", "GARCIA", "JOHNSON", "OKAFOR", "PATEL", "KOWALSKI", "BROWN", "TANAKA", "MARTINEZ",
        "O'BRIEN", "WILLIAMS", "HASSAN", "LEE", "DUBOIS", "ANDERSON", "ROSSI", "KIM", "MULLER", "SANTOS"]
STREETS = ["MAIN ST", "OAK AVE", "BEACH BLVD", "SAN JOSE BLVD", "ATLANTIC BLVD", "PINE CT", "RIVER RD", "LAKE DR"]
CITIES = [("JACKSONVILLE", "FL", 12), ("ORLANDO", "FL", 12), ("TAMPA", "FL", 12), ("SAVANNAH", "GA", 13),
          ("ATLANTA", "GA", 13), ("MIAMI", "FL", 12), ("GAINESVILLE", "FL", 12), ("CHARLESTON", "SC", 45)]
OCCUPATIONS = ["NURSE", "TEACHER", "ENGINEER", "RETIRED", "MECHANIC", "ACCOUNTANT", "STUDENT", "CHEF"]


def rand_date(rng: random.Random, start: int, end: int) -> date:
    a, b = date(start, 1, 1), date(end, 12, 31)
    return a + timedelta(days=rng.randint(0, (b - a).days))


def rand_number(rng: random.Random, digits: int) -> int:
    return rng.randint(0, 10 ** rng.randint(1, digits) - 1)


def value_for(spec, rng: random.Random, person: dict):
    """A value for one field. person holds the customer's core identity so related fields agree."""
    s, d = spec.semantic, spec.digits
    if s == "first_name":
        return person["first"]
    if s == "last_name":
        return person["last"]
    if s == "middle_name":
        return rng.choice(["", "", "A", "LEE", "MARIE", "J"])
    if s == "display_name":
        return f"{person['first']} {person['last']}"[:d]
    if s == "name_prefix":
        return rng.choice(["", "MR", "MS", "DR"])
    if s == "name_suffix":
        return rng.choice(["", "", "JR", "SR", "III"])
    if s == "city":
        return person["city"]
    if s == "state":
        return person["state"]
    if s == "city_state":
        return f"{person['city']} {person['state']}"[:d]
    if s == "zip":
        return person["zip"]
    if s == "street":
        return f"{rng.randint(1, 9999)} {rng.choice(STREETS)}"[:d] if rng.random() < 0.6 else ""
    if s == "address_line":
        return ""  # rebuilt from name/address by mailing_lines()
    if s == "country":
        return rng.choice(["", "", "", "UNITED STATES", "CANADA"])
    if s == "country_abbr":
        return rng.choice(["US", "US", "US", "CA", "MX"])
    if s == "occupation":
        return rng.choice(OCCUPATIONS)
    if s == "code_text":
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ0123456789"
        return "".join(rng.choice(alphabet) for _ in range(rng.randint(0, d))) if rng.random() < 0.5 else ""
    if s == "date5":
        return rand_date(rng, 1990, 2026) if rng.random() < 0.7 else None
    if s == "date8":
        return rand_date(rng, 1935, 2008)
    if s == "time4":
        return rng.randint(0, 23) * 100 + rng.randint(0, 59)
    if s == "phone":
        return rng.randint(2002000000, 9899999999) if rng.random() < 0.8 else 0
    if s == "coordinate":
        whole = 10 ** (d - spec.scale) - 1
        return rng.randint(-whole * 10 ** spec.scale, whole * 10 ** spec.scale)
    if s == "amount":
        return rand_number(rng, d) if rng.random() < 0.5 else 0
    if s == "flag":
        return rng.randint(0, 9 if d == 1 else 30) if rng.random() < 0.7 else 0
    return rand_number(rng, d) if rng.random() < 0.6 else 0


def new_person(rng: random.Random) -> dict:
    city, state, _ = rng.choice(CITIES)
    zip5 = f"{rng.randint(30000, 34999)}"
    return {"first": rng.choice(FIRST), "last": rng.choice(LAST), "city": city, "state": state,
            "zip": zip5 if rng.random() < 0.7 else f"{zip5}-{rng.randint(1000, 9999)}"}


def mailing_lines(values: dict, person: dict) -> None:
    """CFM-LINE{1-4} + CFM-CITY-STATE + CFM-ZIP: the formatted name-and-address lines."""
    lines = [f"{person['first']} {values.get('CFM-MIDDLE-NAME', '')} {person['last']}".replace("  ", " "),
             values.get("CFM-DELIVERY-ADDR", ""), values.get("CFM-ADDITION-ADDR", ""), ""]
    lines = [l for l in lines if l] + [""] * 4
    for i in range(4):
        values[f"CFM-LINE{{{i + 1}}}"] = lines[i][:32]
    values["CFM-CITY-STATE"] = f"{person['city']} {person['state']}"[:22]
    values["CFM-ZIP"] = person["zip"]
