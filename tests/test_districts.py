import json
import unittest

from shapely import box

from scripts import districts, pipeline


def feature(i, kind=4):
    return {"properties": {"gf": kind, "lkz": "BW", "ags": f"081{i:02d}", "gen": f"Kreis {i}",
                           "bez": "Stadtkreis" if i < 9 else "Landkreis"},
            "geometry": box(8 + i / 40, 48, 8 + (i + 1) / 40, 49).__geo_interface__}


class DistrictsTests(unittest.TestCase):
    def test_require_complete_land_boundaries(self):
        items = [feature(i) for i in range(44)] + [feature(5, 2)]
        data = {"crs": {"properties": {"name": "urn:ogc:def:crs:EPSG::4326"}}, "type": "FeatureCollection",
                "numberMatched": 45, "numberReturned": 45, "features": items}
        result = districts.parse(json.dumps(data), "2026-12-29T10:00:00Z")
        self.assertEqual(len(result), 44)
        for change in ({"numberMatched": 47}, {"features": items[:-1]}, {"crs": {"properties": {"name": "xy"}}},
                       {"features": items[:43] + [feature(12), feature(2, 2)]}):
            with self.assertRaises(ValueError):
                districts.parse(json.dumps({**data, **change}), "2026-12-29T10:00:00Z")

    def test_visible_interior_points_only(self):
        row = {"a": 48.5, "o": 8.5, "src": "osm", "preisstatus": "Tarif", "t": "2 € pro Tag", "h": "24/7"}
        areas = [{"id": "1", "name": "A", "typ": "Stadtkreis", "geometry": box(8, 48, 9, 49).__geo_interface__},
                 {"id": "2", "name": "B", "typ": "Landkreis", "geometry": box(8.9, 48, 10, 49).__geo_interface__}]
        rows = [row, {**row, "o": 8.95}, {**row, "o": 8.0}, {**row, "o": 10.1},
                {**row, "nur_details": True}, {**row, "o": 11.1}]
        result = pipeline._bw_stats(rows, box(7, 47, 11, 50).__geo_interface__, areas)
        self.assertEqual(result["gesamt"]["eintraege"], 4)
        self.assertEqual(result["kreise"]["1"]["mit_preis"], 1)
        self.assertEqual(result["kreise"]["2"]["mit_oeffnungszeiten"], 0)
        self.assertEqual(result["ohne_kreis"]["eintraege"], 3)
        for key in result["gesamt"]:
            total = sum(v[key] for v in result["kreise"].values()) + result["ohne_kreis"][key]
            self.assertEqual(total, result["gesamt"][key])
        empty = districts.coverage([], areas)
        self.assertEqual(empty["ohne_kreis"]["eintraege"], 0)
