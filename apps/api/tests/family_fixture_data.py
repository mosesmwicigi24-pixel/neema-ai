"""Hub family metadata for historical catalogue fixtures.

These declarations represent fixture catalogue records, not production rules.
"""
import re


def declare_fixture_families(rows):
    for row in rows:
        name = " ".join(row["name"].lower().split())
        if name in {
            "wooden tray", "aluminium tray", "silver communion tray", "golden communion tray",
            "aluminium 4-stack communion set — 160 cups", "double stacked silver tray set",
            "small wooden communion tray (50 cups)", "small wooden tray", "golden communion tray set",
        }:
            aliases = ["tray", "trays", "communion trays", "communion tray",
                       "holy communion set", "communion set", "trays for communion", "meza ya bwana", "ushirika mtakatifu"]
            if "silver" in name:
                aliases += ["silver trays", "silver tray", "silver tray set", "silver tray sets",
                            "silver communion trays"]
            if "golden" in name:
                aliases += ["golden trays", "golden communion trays"]
            row["catalog_metadata"] = {"family_key": "trays", "family_name": "Trays",
                                       "family_aliases": aliases}
        elif name in {"silver bread tray", "gold bread tray", "golden bread tray",
                      "small bread tray container (size 10)", "small bread tray containers(size 10)"}:
            row["catalog_metadata"] = {"family_key": "trays", "family_name": "Trays",
                                       "family_aliases": ["tray", "trays", "bread tray", "bread trays",
                                                          "bread plate", "bread plates"]}
        elif name in {"communion wafer bread 200pcs", "communion wafer bread 500pcs",
                      "holy communion bread 1000 pcs"}:
            count = int(re.search(r"\d+", name).group())
            row["catalog_metadata"] = {"family_key": "communion-bread", "family_name": "Communion Bread",
                                       "family_aliases": ["communion bread", "communion wafer bread",
                                                          "communion wafers", "mkate wa ushirika"],
                                       "selling_unit": "pack", "units_per_sale": count}
        elif name == "communion refiller kettle (silver)":
            row["catalog_metadata"] = {"family_key": "kettles", "family_name": "Kettles",
                                       "family_aliases": ["kettle", "kettles"]}
        elif name == "small chalice cup":
            row["catalog_metadata"] = {"family_key": "chalices", "family_name": "Chalices",
                                       "family_aliases": ["chalices"]}
        elif name in {"plastic communion cups", "silver communion cups", "pre-packed communion cups",
                      "glass cups", "small golden communion cups"} and not row.get("catalog_metadata"):
            row["catalog_metadata"] = {"family_key": "cups", "family_name": "Communion Cups",
                                       "family_aliases": ["cups", "communion cups", "holy communion cups",
                                                          "vikombe vya ushirika"]}
        elif name in {"tallit (prayer shawl) - medium", "large prayer shawl / tallit"}:
            row["catalog_metadata"] = {"family_key": "tallits", "family_name": "Prayer Shawls and Tallits",
                                       "family_aliases": ["prayer shawl", "prayer shawls", "tallit", "tallits",
                                                          "jewish cloth"]}
    return rows
