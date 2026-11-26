"""Common permit categories shared by every county.

Each county names its permit types differently. El Dorado says "ONLINE
RESIDENTIAL ROOF REPLACEMENT"; Placer will say something else. To compare
counties on one chart, every county-specific type is mapped here to one
shared category, plus a sector (residential, commercial, public, other).

When a new county is added, add its types to TYPE_MAP. Any type that is not
mapped shows up as category "Other" and load-postgres prints a warning
listing it, so nothing is silently miscounted.
"""

# category -> plain-English description (shown on the dashboard)
CATEGORIES = {
    "Roofing": "Reroofs and roof replacements",
    "Solar & storage": "Solar panels and home batteries",
    "Electrical": "Service panels, EV chargers, rewiring",
    "Mechanical / HVAC": "Heating, air conditioning, water heaters on gas",
    "Plumbing": "Water heaters, repipes, sewer and water lines",
    "New homes & ADUs": "Accessory dwelling units and manufactured homes",
    "Residential building": "General residential permits: new houses, "
                            "additions and remodels (the subtype says which)",
    "Accessory structures": "Decks, patio covers, garages, sheds, barns",
    "Pools & spas": "Pools and spas",
    "Commercial building": "Commercial construction and tenant improvements",
    "Grading & demolition": "Site grading and demolition",
    "Public right-of-way": "Work in county roads: encroachments, signs",
    "Administrative": "Reviews and records that are not construction work",
    "Other": "Types not yet mapped to a category",
}

# (county, permit_type) -> (category, sector)
TYPE_MAP = {
    "el_dorado": {
        "ONLINE RESIDENTIAL ROOF REPLACEMENT": ("Roofing", "residential"),
        "ROOF REPLACEMENT": ("Roofing", "residential"),
        "ONLINE RESIDENTIAL SOLAR": ("Solar & storage", "residential"),
        "RESIDENTIAL SOLAR": ("Solar & storage", "residential"),
        "COMMERCIAL SOLAR": ("Solar & storage", "commercial"),
        "ONLINE RESIDENTIAL ELECTRICAL": ("Electrical", "residential"),
        "RESIDENTIAL ELECTRICAL": ("Electrical", "residential"),
        "COMMERCIAL ELECTRICAL": ("Electrical", "commercial"),
        "ONLINE RESIDENTIAL MECHANICAL": ("Mechanical / HVAC", "residential"),
        "RESIDENTIAL MECHANICAL": ("Mechanical / HVAC", "residential"),
        "COMMERCIAL MECHANICAL": ("Mechanical / HVAC", "commercial"),
        "ONLINE RESIDENTIAL PLUMBING": ("Plumbing", "residential"),
        "RESIDENTIAL PLUMBING": ("Plumbing", "residential"),
        "COMMERCIAL PLUMBING": ("Plumbing", "commercial"),
        "RESIDENTIAL ACCESSORY DWELLING UNIT": ("New homes & ADUs", "residential"),
        "RESIDENTIAL MANUFACTURED HOME": ("New homes & ADUs", "residential"),
        "RESIDENTIAL": ("Residential building", "residential"),
        "RESIDENTIAL REPLACE": ("Residential building", "residential"),
        "RESIDENTIAL TEMPORARY": ("Residential building", "residential"),
        "RESIDENTIAL ACCESSORY STRUCTURE": ("Accessory structures", "residential"),
        "AGRICULTURE BUILDING": ("Accessory structures", "other"),
        "RESIDENTIAL POOL SPA": ("Pools & spas", "residential"),
        "COMMERCIAL": ("Commercial building", "commercial"),
        "RESIDENTIAL GRADING": ("Grading & demolition", "residential"),
        "COMMERCIAL GRADING": ("Grading & demolition", "commercial"),
        "RESIDENTIAL DEMOLITION": ("Grading & demolition", "residential"),
        "DOT COMMUNITY SIGNS": ("Public right-of-way", "public"),
        "DOT ENCROACHMENT": ("Public right-of-way", "public"),
        "DOT GRADING": ("Public right-of-way", "public"),
        "DOT OBSTRUCTION": ("Public right-of-way", "public"),
        # TRPA = Tahoe Regional Planning Agency review, for Lake Tahoe parcels.
        "TRPA": ("Administrative", "other"),
        "ACTIVITY TRPA": ("Administrative", "other"),
        "ACTIVITY DISASTER": ("Administrative", "other"),
        "ACTIVITY PARCEL RESEARCH": ("Administrative", "other"),
        "OPUS FOR SYMBIUM USE ONLY": ("Administrative", "other"),
    },
}

# County facts that the dashboard and findings need to state honestly.
COUNTIES = {
    "el_dorado": {
        "county_name": "El Dorado County",
        "state": "CA",
        "portal_url": "https://edc-trk.aspgov.com/etrakit/",
        "portal_software": "eTRAKiT (CentralSquare)",
        # On the public printable permit (found Nov 26, 2026); never on
        # the detail page. Rows collected index-only may still lack them.
        "publishes_valuation": True,
        "publishes_contractor": True,
    },
}
