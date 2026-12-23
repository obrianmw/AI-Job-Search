"""Works out where a vacancy is, from the free text that job sites and adverts use for its location."""
import re

HOME = "Malawi"  # Until the profile has a location.
WORLDWIDE, SEVERAL, UNKNOWN = "Worldwide", "Several countries", "Not stated"

NAMES = """Afghanistan Albania Algeria Andorra Angola Argentina Armenia Australia Austria Azerbaijan Bahamas Bahrain Bangladesh Barbados
Belarus Belgium Belize Benin Bhutan Bolivia Bosnia_and_Herzegovina Botswana Brazil Brunei Bulgaria Burkina_Faso Burundi Cambodia Cameroon
Canada Cape_Verde Central_African_Republic Chad Chile China Colombia Comoros Congo Costa_Rica Croatia Cuba Cyprus Czechia DR_Congo Denmark
Djibouti Dominican_Republic Ecuador Egypt El_Salvador Equatorial_Guinea Eritrea Estonia Eswatini Ethiopia Fiji Finland France Gabon Gambia
Georgia Germany Ghana Greece Guatemala Guinea Guinea-Bissau Guyana Haiti Honduras Hong_Kong Hungary Iceland India Indonesia Iran Iraq
Ireland Israel Italy Ivory_Coast Jamaica Japan Jordan Kazakhstan Kenya Kosovo Kuwait Kyrgyzstan Laos Latvia Lebanon Lesotho Liberia Libya
Liechtenstein Lithuania Luxembourg Madagascar Malawi Malaysia Maldives Mali Malta Mauritania Mauritius Mexico Moldova Monaco Mongolia
Montenegro Morocco Mozambique Myanmar Namibia Nepal Netherlands New_Zealand Nicaragua Niger Nigeria North_Korea North_Macedonia Norway Oman
Pakistan Palestine Panama Papua_New_Guinea Paraguay Peru Philippines Poland Portugal Puerto_Rico Qatar Romania Russia Rwanda Saudi_Arabia
Senegal Serbia Seychelles Sierra_Leone Singapore Slovakia Slovenia Somalia South_Africa South_Korea South_Sudan Spain Sri_Lanka Sudan
Suriname Sweden Switzerland Syria Taiwan Tajikistan Tanzania Thailand Timor-Leste Togo Trinidad_and_Tobago Tunisia Turkey Turkmenistan
Uganda Ukraine United_Arab_Emirates United_Kingdom United_States Uruguay Uzbekistan Venezuela Vietnam Yemen Zambia Zimbabwe
Africa Asia Europe EMEA APAC LATAM Oceania""".split()
ALIASES = {
    "Malawi": "Lilongwe, Blantyre, Mzuzu, Zomba, Kasungu, Mangochi, Karonga, Salima, Nkhotakota, Nkhata Bay, Mchinji, Dedza, Ntcheu, Balaka, "
              "Machinga, Liwonde, Mulanje, Thyolo, Chikwawa, Nsanje, Mwanza, Neno, Phalombe, Chiradzulu, Dowa, Ntchisi, Rumphi, Mzimba, Chitipa, Likoma, Limbe",
    "United States": "USA, U.S., U.S.A., US, United States of America, New York, New Jersey, New Mexico, California, San Francisco, Los Angeles, Texas, Austin, "
                     "Chicago, Boston, Seattle, Washington, Florida, Colorado, Denver, Atlanta",
    "United Kingdom": "UK, U.K., Great Britain, England, Scotland, Wales, Northern Ireland, London, Manchester, Edinburgh",
    "United Arab Emirates": "UAE, Dubai, Abu Dhabi", "South Africa": "Johannesburg, Cape Town, Pretoria, Durban, Gauteng", "Kenya": "Nairobi, Mombasa",
    "Zambia": "Lusaka, Ndola, Kitwe", "Tanzania": "Dar es Salaam, Dodoma, Arusha", "Zimbabwe": "Harare, Bulawayo", "Mozambique": "Maputo, Tete, Nampula",
    "Uganda": "Kampala", "Rwanda": "Kigali", "Ethiopia": "Addis Ababa", "Nigeria": "Lagos, Abuja", "Ghana": "Accra", "Botswana": "Gaborone", "Namibia": "Windhoek",
    "Germany": "Deutschland, Berlin, Munich, München, Hamburg, Frankfurt, Cologne, Köln, Stuttgart, Düsseldorf, Leipzig", "Austria": "Vienna, Wien",
    "France": "Paris, Lyon", "Netherlands": "The Netherlands, Holland, Amsterdam, Rotterdam", "Spain": "Madrid, Barcelona", "Portugal": "Lisbon, Porto",
    "Ireland": "Dublin", "Italy": "Rome, Milan", "Switzerland": "Zurich, Zürich, Geneva", "Belgium": "Brussels", "Sweden": "Stockholm", "Denmark": "Copenhagen",
    "Poland": "Warsaw, Krakow", "Canada": "Toronto, Vancouver, Montreal", "Australia": "Sydney, Melbourne", "India": "Bangalore, Bengaluru, Mumbai, Delhi, New Delhi, Hyderabad",
    "Czechia": "Czech Republic, Prague", "Turkey": "Türkiye, Istanbul", "Ivory Coast": "Côte d'Ivoire", "Eswatini": "Swaziland", "South Korea": "Korea, Republic of Korea, Seoul",
    "DR Congo": "DRC, Democratic Republic of the Congo, Congo, The Democratic Republic of the", "Russia": "Russian Federation", "Vietnam": "Viet Nam",
    "Cape Verde": "Cabo Verde", "Europe": "European Union, EU", "LATAM": "Latin America, South America", "Asia": "APAC",
}
LOOKUP = {n.replace("_", " ").lower(): n.replace("_", " ") for n in NAMES}
LOOKUP.update({a.strip().lower(): name for name, names in ALIASES.items() for a in names.split(", ")})
# Longest first, so "Papua New Guinea" isn't also read as "Guinea".
PLACE = re.compile(r"(?<!\w)(" + "|".join(re.escape(n) for n in sorted(LOOKUP, key=len, reverse=True)) + r")(?!\w)", re.I)
ANYWHERE = re.compile(r"\b(worldwide|anywhere|global(ly)?)\b", re.I)


def countries(text):
    return list(dict.fromkeys(LOOKUP[m.group(1).lower()] for m in PLACE.finditer(text or "")
                              if m.group(1) not in ("us", "Us", "eu")))  # The word "us" isn't the country.


def home_country(profile):
    return next(iter(countries(profile.location)[-1:]), HOME)


def country_of(v, home):
    """One label for where the work is: a country or region, or one of the three constants above."""
    found = countries(v.location)
    if ANYWHERE.search(v.location or ""):
        return WORLDWIDE
    if len(found) == 1:
        return found[0]
    if found:
        return SEVERAL
    if v.remote:
        return WORLDWIDE
    # Local adverts often say only "Head Office" or a district, and name the country in the text.
    return home if home in countries(v.description) else UNKNOWN
