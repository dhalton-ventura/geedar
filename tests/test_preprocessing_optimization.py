#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit and equivalence tests for GEEDaR preprocessing optimizations."""

import json
import math
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import ee
import numpy as np
import pandas

from geedar_core.app import GeedarApp
from geedar_core.cloud_algorithm import CloudAlgorithm
from geedar_core.demand import Demand
from geedar_core.instrument import Instrument
from geedar_core.local_algorithm import LocalAlgorithm
from geedar_core.options import UserOptions
from geedar_core.product import Product
from geedar_core.reducer import Reducer
from geedar_core.station import VirtualStation
from geedar_core.variable import Variable


class Geometry:
    """Minimal stand-in for ee.Geometry (type name 'Geometry') for offline tests."""

    def __init__(self, geojson, area_value=31415.9, centroid_coords=None):
        self._geojson = geojson
        self._area_value = area_value
        self._centroid_coords = centroid_coords or [-45.0, -15.0]
        self.area_calls = 0
        self.centroid_calls = 0

    def area(self):
        self.area_calls += 1
        val = self._area_value

        class _Num:
            def getInfo(self_inner):
                return val

        return _Num()

    def centroid(self):
        self.centroid_calls += 1
        coords = self._centroid_coords

        class _Pt:
            def getInfo(self_inner):
                return {"type": "Point", "coordinates": coords}

        return _Pt()


class ImageCollection:
    """Minimal stand-in for ee.ImageCollection (type name 'ImageCollection')."""

    def __init__(self, *args, **kwargs):
        self.filter_bounds_calls = 0

    def merge(self, other):
        return self

    def combine(self, other, overwrite=False):
        return self

    def sort(self, prop):
        return self

    def filterBounds(self, aoi):
        self.filter_bounds_calls += 1
        return self


class _FakeReducer:
    pass


_FakeReducer.__name__ = "Reducer"
ReducerFakeCls = type("Reducer", (), {})


def _make_common_bands():
    keys = [
        "blue", "green", "red", "NIR", "SWIR", "wl400", "wl440", "wl490",
        "wl620", "wl665", "wl675", "wl680", "wl705", "wl740", "wl780", "wl800",
        "wl900", "wl1200", "wl1500", "wl2000", "wl10500", "wl11500",
    ]
    d = {k: -1 for k in keys}
    d["blue"] = 0
    d["green"] = 1
    d["red"] = 2
    d["NIR"] = 3
    return d


def _make_catalogs():
    inst = Instrument(1, "OLI", "Landsat", 16, "desc", "L8")
    var = Variable(1, "red", "sr", "Red band", "red")
    fake_coll = ImageCollection()

    prod_base = {
        "product_code": 314,
        "product_name": "L8_TEST",
        "description": "Test L8",
        "instrument": inst,
        "collection": fake_coll,
        "start_date": "2013-03-18",
        "fixed_time": "",
        "scale_ref_band": "SR_B4",
        "rough_scale": 30,
        "need_to_mosaic": True,
        "band_list": ["SR_B2", "SR_B3", "SR_B4", "SR_B5"],
        "quality_layer_names": [],
        "quality_layer_inds": [],
        "quality_layer_start_bits": [],
        "quality_layer_end_bits": [],
        "test_expression": [],
        "scaling_factor": [],
        "offset": [],
        "data_band_inds": [0, 1, 2, 3],
        "common_bands": _make_common_bands(),
        "vis_params": {"bands": ["SR_B4"], "min": 0, "max": 2000},
    }
    prod_l5 = dict(prod_base, product_code=312, product_name="L5_TEST",
                   collection=ImageCollection(),
                   start_date="1984-03-16", mission_end_date="2012-05-05")
    prod_s2 = dict(prod_base, product_code=201, product_name="S2_TEST",
                   collection=ImageCollection(),
                   start_date="2015-06-27")

    cloud_algo = CloudAlgorithm({
        "algo_code": 15,
        "name": "DummyCloud",
        "description": "desc",
        "ref": "ref",
        "required_bands": [],
        "main_function": lambda p, vs, ic, opts: ic,
        "aux_functions": [],
        "export_vars": [],
        "export_bands": [],
        "options": None,
    })
    local_algo = LocalAlgorithm({
        "algo_code": 0,
        "name": "none",
        "description": "none",
        "ref": "",
        "required_bands": [],
        "applicable_suffixes": [],
        "function": lambda df, opts: df,
        "options": None,
    })
    ee_red = ReducerFakeCls()
    reducer = Reducer(1, ee_red, ["median"], "median")

    return {
        "product_catalog": {
            201: Product(prod_s2),
            312: Product(prod_l5),
            314: Product(prod_base),
        },
        "cloud_algo_catalog": {15: cloud_algo},
        "local_algo_catalog": {0: local_algo},
        "reducer_catalog": {1: reducer},
        "instrument_catalog": {1: inst},
        "variable_catalog": {1: var},
    }


def _make_fake_ee_geometry_ctor():
    def _ctor(geojson):
        return Geometry(geojson)

    return _ctor


class TestStationCaching(unittest.TestCase):
    def test_area_cached_and_invalidated_on_update(self):
        fake1 = Geometry({"type": "Point", "coordinates": [-45, -15]}, 100.0)
        fake2 = Geometry({"type": "Point", "coordinates": [-46, -16]}, 250.0)
        vs = VirtualStation(fake1, "S1", "Station 1", lat=-15.0, long=-45.0)
        self.assertEqual(fake1.centroid_calls, 0)
        self.assertEqual(vs.get_aoi_area(), 100.0)
        self.assertEqual(vs.get_aoi_area(), 100.0)
        self.assertEqual(fake1.area_calls, 1)

        vs.update_aoi(fake2)
        self.assertEqual(vs.get_aoi_area(), 250.0)
        self.assertEqual(fake2.area_calls, 1)

    def test_precomputed_area_skips_rpc(self):
        fake = Geometry({"type": "Polygon", "coordinates": []}, 999.0)
        vs = VirtualStation(
            fake, "S2", "Station 2", lat=-15.0, long=-45.0, aoi_area=31415.9
        )
        self.assertEqual(vs.get_aoi_area(), 31415.9)
        self.assertEqual(fake.area_calls, 0)
        self.assertEqual(fake.centroid_calls, 0)

    def test_invalid_aoi_area_raises(self):
        fake = Geometry({"type": "Point", "coordinates": [-45, -15]})
        with self.assertRaises(TypeError):
            VirtualStation(fake, "S1", lat=0.0, long=0.0, aoi_area=True)
        with self.assertRaises(ValueError):
            VirtualStation(fake, "S1", lat=0.0, long=0.0, aoi_area=-10.0)


class TestProductMissionEndDate(unittest.TestCase):
    def test_products_catalog_has_retired_end_dates(self):
        with mock.patch("ee.ImageCollection", side_effect=lambda *a, **k: ImageCollection()):
            import importlib
            import products
            importlib.reload(products)
            cat = products.product_catalog
            self.assertEqual(cat[311].mission_end_date, date(1993, 11, 18))
            self.assertEqual(cat[312].mission_end_date, date(2012, 5, 5))
            self.assertEqual(cat[313].mission_end_date, date(2024, 1, 19))
            self.assertIsNone(cat[201].mission_end_date)
            self.assertIsNone(cat[314].mission_end_date)
            self.assertIsNone(cat[315].mission_end_date)

    def test_mission_end_date_preserved_by_new_and_reset(self):
        cats = _make_catalogs()
        p312 = cats["product_catalog"][312]
        self.assertEqual(p312.mission_end_date, date(2012, 5, 5))
        p_new = p312.new()
        self.assertEqual(p_new.mission_end_date, date(2012, 5, 5))
        p_new.mission_end_date = date(2000, 1, 1)
        p_new.reset()
        self.assertEqual(p_new.mission_end_date, date(2012, 5, 5))

    def test_optimize_collection_short_circuits_before_start_and_after_end(self):
        cats = _make_catalogs()
        fake_aoi = Geometry({"type": "Point", "coordinates": [-45, -15]})
        vs = VirtualStation(fake_aoi, "S1", lat=-15.0, long=-45.0, aoi_area=100.0)

        p201 = cats["product_catalog"][201].new()
        p312 = cats["product_catalog"][312].new()

        with mock.patch("geedar_core.product.ee.ImageCollection", side_effect=lambda *a, **k: ImageCollection()):
            # S2 requested in 2008 (before start_date 2015-06-27)
            caller_dates = ["2008-11-09", "2008-11-10"]
            p201.optimize_collection(
                vs, start_date="2008-11-09", end_date="2008-11-10",
                date_list=caller_dates
            )
            self.assertEqual(p201.available_dates, [])
            self.assertTrue(p201._optimized)
            self.assertEqual(caller_dates, ["2008-11-09", "2008-11-10"])
            self.assertEqual(p201.original_collection.filter_bounds_calls, 0)

            # L5 requested in 2022 (after mission_end_date 2012-05-05)
            p312.optimize_collection(
                vs, start_date="2022-01-01", end_date="2022-01-05",
                date_list=["2022-01-01", "2022-01-05"]
            )
            self.assertEqual(p312.available_dates, [])
            self.assertTrue(p312._optimized)
            self.assertEqual(p312.original_collection.filter_bounds_calls, 0)

    def test_mosaic_by_date_homogenizes_band_order(self):
        cats = _make_catalogs()
        p_no_scale = cats["product_catalog"][201].new()
        p_with_scale = cats["product_catalog"][314].new()
        p_with_scale.scaling_factor = [1, 1, 1, 1]
        p_with_scale.offset = [0, 0, 0, 0]

        class _FakeEEList:
            def __init__(self, items):
                self.items = list(items.items if isinstance(items, _FakeEEList) else items)

            def filter(self, flt):
                allowed = set(flt["allowed"])
                return _FakeEEList([x for x in self.items if x in allowed])

        class _FakeEEImg:
            def __init__(self, bands):
                self.bands = list(bands)
                self.selected = None
                self.renamed = None

            def bandNames(self):
                return _FakeEEList(self.bands)

            def propertyNames(self):
                return []

            def toDictionary(self, names):
                class _D:
                    def remove(self_d, keys, ignore):
                        return {}
                return _D()

            def select(self, bands):
                self.selected = bands.items if isinstance(bands, _FakeEEList) else bands
                return self

            def projection(self):
                return "proj"

            def set(self, *args, **kwargs):
                return self

            def setDefaultProjection(self, proj):
                return self

            def rename(self, bands):
                self.renamed = bands.items if isinstance(bands, _FakeEEList) else bands
                return self

        class _FakeLocalColl:
            def __init__(self, imgs):
                self.imgs = imgs
                self.selected_lists = []

            def filter(self, flt):
                return self

            def first(self):
                return self.imgs[0]

            def iterate(self, fn, acc):
                for im in self.imgs:
                    acc = fn(im, acc)
                return acc

            def map(self, fn):
                for im in self.imgs:
                    fn(im)
                    self.selected_lists.append(im.selected)
                return self

            def reduce(self, reducer):
                return _FakeEEImg([])

        class _FakeEEString:
            def __init__(self, s):
                self.s = s

            def slice(self, a, b):
                return self.s[a:b]

        class _FakeEEDate:
            def __init__(self, d):
                self.d = d

            def advance(self, n, unit):
                return self.d

        with (
            mock.patch("geedar_core.product.ee.String", side_effect=_FakeEEString),
            mock.patch("geedar_core.product.ee.Date", side_effect=_FakeEEDate),
            mock.patch("geedar_core.product.ee.Filter.date", return_value="df"),
            mock.patch(
                "geedar_core.product.ee.Filter.inList",
                side_effect=lambda k, lst: {"allowed": lst.items if isinstance(lst, _FakeEEList) else lst},
            ),
            mock.patch("geedar_core.product.ee.List", side_effect=_FakeEEList),
            mock.patch("geedar_core.product.ee.Image", side_effect=lambda x: x),
            mock.patch("geedar_core.product.ee.Reducer.median", return_value="med"),
        ):
            # Case 1: no scaling_factor/offset -> intersect images in product.band_list order
            coll1 = _FakeLocalColl([
                _FakeEEImg(["EXTRA1", "SR_B5", "SR_B2", "SR_B4", "SR_B3"]),
                _FakeEEImg(["SR_B3", "SR_B4", "SR_B2", "EXTRA2"]),
            ])
            res1 = p_no_scale._mosaic_by_date("2017-04-29 11:05", coll1)
            expected_intersect = ["SR_B2", "SR_B3", "SR_B4"]
            self.assertEqual(coll1.selected_lists, [expected_intersect, expected_intersect])
            self.assertEqual(res1.renamed, expected_intersect)

            # Case 2: scaling_factor & offset set -> exact product.band_list order
            coll2 = _FakeLocalColl([
                _FakeEEImg(["SR_B5", "SR_B2", "SR_B4", "SR_B3"]),
                _FakeEEImg(["SR_B3", "SR_B4", "SR_B2", "SR_B5"]),
            ])
            res2 = p_with_scale._mosaic_by_date("2017-04-29 11:05", coll2)
            self.assertEqual(coll2.selected_lists, [p_with_scale.band_list, p_with_scale.band_list])
            self.assertEqual(res2.renamed, p_with_scale.band_list)


class TestDemandLazyInitAndDedup(unittest.TestCase):
    def _make_station(self):
        fake = Geometry({"type": "Point", "coordinates": [-45, -15]}, 31415.9)
        return VirtualStation(fake, "S1", lat=-15.0, long=-45.0, aoi_area=31415.9)

    def test_eager_init_calls_optimize_once(self):
        cats = _make_catalogs()
        vs = self._make_station()
        with mock.patch.object(Product, "optimize_collection", autospec=True) as mock_opt:
            def _fake_opt(self_p, *a, **k):
                self_p.available_dates = []
                self_p.start_date = date(2020, 1, 1)
                self_p.end_date = date(2020, 1, 2)
                self_p.date_list = ["2020-01-01"]
                self_p._optimized = True

            mock_opt.side_effect = _fake_opt
            d = Demand(
                vs,
                cats["product_catalog"][314],
                cats["cloud_algo_catalog"][15],
                cats["reducer_catalog"][1],
                cats["local_algo_catalog"][0],
                start_date="2020-01-01",
                end_date="2020-01-02",
                date_list=["2020-01-01"],
                lazy_init=False,
            )
            self.assertEqual(mock_opt.call_count, 1)
            self.assertEqual(d._n_image_groups, 0)

    def test_lazy_init_defers_optimize_until_execute(self):
        cats = _make_catalogs()
        vs = self._make_station()
        with mock.patch.object(Product, "optimize_collection", autospec=True) as mock_opt:
            def _fake_opt(self_p, *a, **k):
                self_p.available_dates = []
                self_p.start_date = date(2020, 1, 1)
                self_p.end_date = date(2020, 1, 2)
                self_p.date_list = ["2020-01-01"]
                self_p._optimized = True

            mock_opt.side_effect = _fake_opt
            d = Demand(
                vs,
                cats["product_catalog"][314],
                cats["cloud_algo_catalog"][15],
                cats["reducer_catalog"][1],
                cats["local_algo_catalog"][0],
                start_date="2020-01-01",
                end_date="2020-01-02",
                date_list=["2020-01-01"],
                lazy_init=True,
            )
            self.assertEqual(mock_opt.call_count, 0)
            res = d.execute()
            self.assertEqual(mock_opt.call_count, 1)
            self.assertIn("time_series", res)

    def test_group_images_skips_area_when_no_dates(self):
        cats = _make_catalogs()
        fake = Geometry({"type": "Point", "coordinates": [-45, -15]}, 31415.9)
        vs = VirtualStation(fake, "S1", lat=-15.0, long=-45.0)  # no precomputed area
        with mock.patch.object(Product, "optimize_collection", autospec=True) as mock_opt:
            def _fake_opt(self_p, *a, **k):
                self_p.available_dates = []
                self_p.start_date = date(2020, 1, 1)
                self_p.end_date = date(2020, 1, 2)
                self_p.date_list = []
                self_p._optimized = True

            mock_opt.side_effect = _fake_opt
            d = Demand(
                vs,
                cats["product_catalog"][314],
                cats["cloud_algo_catalog"][15],
                cats["reducer_catalog"][1],
                cats["local_algo_catalog"][0],
                start_date="2020-01-01",
                end_date="2020-01-02",
            )
            self.assertEqual(fake.area_calls, 0)
            self.assertEqual(d._n_image_groups, 0)

    def test_group_images_handles_zero_area_point(self):
        cats = _make_catalogs()
        fake = Geometry({"type": "Point", "coordinates": [-45, -15]}, 0.0)
        vs = VirtualStation(fake, "S1", lat=-15.0, long=-45.0, aoi_area=0.0)
        with mock.patch.object(Product, "optimize_collection", autospec=True) as mock_opt:
            def _fake_opt(self_p, *a, **k):
                self_p.available_dates = ["2020-01-01 12:00", "2020-01-02 12:00"]
                self_p.start_date = date(2020, 1, 1)
                self_p.end_date = date(2020, 1, 2)
                self_p.date_list = []
                self_p._optimized = True

            mock_opt.side_effect = _fake_opt
            d = Demand(
                vs,
                cats["product_catalog"][314],
                cats["cloud_algo_catalog"][15],
                cats["reducer_catalog"][1],
                cats["local_algo_catalog"][0],
            )
            self.assertEqual(d._n_image_groups, 1)
            self.assertGreater(d._group_size, 0)


class TestGeedarAppOptimizations(unittest.TestCase):
    def _mock_batch_buffers(self, point_specs):
        return {
            (lon, lat, rad): {
                "type": "Polygon" if rad > 0 else "Point",
                "coordinates": [[[lon, lat], [lon + 0.001, lat], [lon, lat + 0.001], [lon, lat]]]
                if rad > 0 else [lon, lat],
            }
            for lon, lat, rad in dict.fromkeys(point_specs)
        }

    def test_mode1_preprocessing_and_sepcols(self):
        cats = _make_catalogs()
        repo_root = Path(__file__).resolve().parents[1]
        csv_path = str(repo_root / "_test" / "test_input_mode1.csv")
        opts = UserOptions([
            csv_path, "-r:100", "-t:2", "-s",
            "-c:[P201C15L0R1,P312C15L0R1,P314C15L0R1]",
        ])
        with (
            mock.patch.object(
                GeedarApp, "_batch_point_buffers",
                side_effect=self._mock_batch_buffers,
            ) as mock_buf,
            mock.patch("geedar_core.app.ee.Geometry", side_effect=_make_fake_ee_geometry_ctor()),
        ):
            app = GeedarApp(opts, cache_file=False, **cats)

        # 16 rows * 3 demand codes * 5 days = 240 rows
        self.assertEqual(len(app._validated_user_df), 240)
        self.assertEqual(len(app._primer_df), 240)
        # 5 unique stations * 3 demand codes = 15 demands
        self.assertEqual(len(app._demand_df), 15)
        self.assertEqual(list(app._demand_df.columns), [*GeedarApp._demand_cols_dict, "demand_code"])
        # Expected order: site_a x [P201, P312, P314], site_b x [...], ...
        first_three = app._demand_df.iloc[:3]["demand_code"].tolist()
        self.assertEqual(first_three, ["P201C15L0R1", "P312C15L0R1", "P314C15L0R1"])
        # Batch buffer called once for all unique stations
        self.assertEqual(mock_buf.call_count, 1)
        # All demands are lazy and reuse VirtualStation per station
        demand_dict = app._proc_dict["demand"]["dict"]
        self.assertEqual(len(demand_dict), 15)
        d1 = demand_dict[1]["demand_obj"]
        d2 = demand_dict[2]["demand_obj"]
        self.assertIs(d1.virtual_station, d2.virtual_station)
        self.assertFalse(d1._prepared)
        self.assertAlmostEqual(d1.virtual_station.get_aoi_area(), math.pi * 100 ** 2, places=3)

        # Populate synthetic time_series including list values and test _build_result_df + _to_separate_cols
        d1._time_series = pandas.DataFrame(
            {
                "station_code": ["site_a"],
                "demand_code": ["P201C15L0R1"],
                "red_median": [250.5],
                "pix_list": [[1.0, 2.0]],
            },
            index=pandas.to_datetime(["2012-02-03 13:10"]),
        )
        d2._time_series = pandas.DataFrame(
            {
                "station_code": ["site_a"],
                "demand_code": ["P312C15L0R1"],
                "red_median": [240.0],
            },
            index=pandas.to_datetime(["2012-02-03 12:45"]),
        )
        result_df = app._build_result_df()
        app._proc_dict["result"]["result_df"] = result_df
        m1 = (
            (result_df["station_code"] == "site_a")
            & (result_df["img_date"] == "2012-02-03")
            & (result_df["demand_code"] == "P201C15L0R1")
        )
        self.assertEqual(result_df.loc[m1, "img_time"].iloc[0], "13:10")
        self.assertEqual(result_df.loc[m1, "red_median"].iloc[0], 250.5)
        self.assertEqual(result_df.loc[m1, "pix_list"].iloc[0], [1.0, 2.0])

        sep_df = app._to_separate_cols()
        s_mask = (sep_df["station_code"] == "site_a") & (sep_df["img_date"] == "2012-02-03")
        self.assertEqual(sep_df.loc[s_mask, "P201C15L0R1_img_time"].iloc[0], "13:10")
        self.assertEqual(sep_df.loc[s_mask, "P201C15L0R1_red_median"].iloc[0], 250.5)
        self.assertEqual(sep_df.loc[s_mask, "P201C15L0R1_pix_list"].iloc[0], [1.0, 2.0])
        self.assertEqual(sep_df.loc[s_mask, "P312C15L0R1_img_time"].iloc[0], "12:45")
        self.assertEqual(sep_df.loc[s_mask, "P312C15L0R1_red_median"].iloc[0], 240.0)

    def test_mode1c_mixed_aoi_and_divergence_warnings(self):
        cats = _make_catalogs()
        repo_root = Path(__file__).resolve().parents[1]
        csv_path = str(repo_root / "_test" / "test_input_mode1c.csv")
        opts = UserOptions([csv_path, "-t:1", "-k", "-c:P314C15L0R1"])

        with (
            mock.patch.object(
                GeedarApp, "_batch_point_buffers",
                side_effect=self._mock_batch_buffers,
            ),
            mock.patch("geedar_core.app.ee.Geometry", side_effect=_make_fake_ee_geometry_ctor()),
            mock.patch(
                "geedar_core.app.extract_from_kml",
                return_value={"MultiPolygon": [{"type": "MultiPolygon", "coordinates": []}]},
            ),
            mock.patch("builtins.input", return_value="y"),
            mock.patch("os.path.isfile", return_value=True),
            mock.patch("os.path.exists", return_value=True),
        ):
            app = GeedarApp(opts, cache_file=False, **cats)

        vdf = app._validated_user_df
        # First row of each station has geojson != 'idem', subsequent rows have 'idem'
        for st in vdf["station_code"].unique():
            sub = vdf.loc[vdf["station_code"] == st]
            self.assertNotEqual(sub.iloc[0]["geojson"], "idem")
            if len(sub) > 1:
                self.assertTrue((sub.iloc[1:]["geojson"] == "idem").all())
                # First-row aoi_radius propagated to duplicates (125 for Caçapava Jusante Moçota)
                if st == "Caçapava Jusante Moçota":
                    self.assertTrue((sub["aoi_radius"] == 125).all())

    def test_mode2b_preprocessing(self):
        cats = _make_catalogs()
        repo_root = Path(__file__).resolve().parents[1]
        csv_path = str(repo_root / "_test" / "test_input_mode2b.csv")
        opts = UserOptions([csv_path, "-k", "-s", "-c:[P201C15L0R1,P314C15L0R1]"])
        with (
            mock.patch("geedar_core.app.ee.Geometry", side_effect=_make_fake_ee_geometry_ctor()),
            mock.patch(
                "geedar_core.app.extract_from_kml",
                return_value={"MultiPolygon": [{"type": "MultiPolygon", "coordinates": []}]},
            ),
            mock.patch("os.path.isfile", return_value=True),
            mock.patch("os.path.exists", return_value=True),
        ):
            app = GeedarApp(opts, cache_file=False, **cats)
        self.assertEqual(len(app._demand_df), 4)
        self.assertEqual(len(app._proc_dict["demand"]["dict"]), 4)
        for info in app._proc_dict["demand"]["dict"].values():
            self.assertFalse(info["demand_obj"]._prepared)

    def test_cache_throttling_flushes_in_finally(self):
        cats = _make_catalogs()
        repo_root = Path(__file__).resolve().parents[1]
        csv_path = str(repo_root / "_test" / "test_input_mode1.csv")
        opts = UserOptions([csv_path, "-r:100", "-c:P314C15L0R1"])

        with (
            mock.patch.object(
                GeedarApp, "_batch_point_buffers",
                side_effect=self._mock_batch_buffers,
            ),
            mock.patch("geedar_core.app.ee.Geometry", side_effect=_make_fake_ee_geometry_ctor()),
        ):
            app = GeedarApp(opts, cache_file=False, **cats)

        app._cache_save_interval_demands = 100
        app._cache_save_interval_seconds = 3600.0
        demand_dict = app._proc_dict["demand"]["dict"]
        keys = sorted(demand_dict.keys())
        for idx, k in enumerate(keys):
            d = demand_dict[k]["demand_obj"]
            if idx == 2:
                d.execute = mock.MagicMock(side_effect=KeyboardInterrupt())
            else:
                d.execute = mock.MagicMock(return_value={"time_series": pandas.DataFrame()})

        with mock.patch.object(app, "_update_cache") as mock_save:
            with self.assertRaises(KeyboardInterrupt):
                app.execute_demands()
            # Exactly one flush inside finally for the 2 completed demands
            self.assertEqual(mock_save.call_count, 1)

    def test_atomic_cache_write_no_leftover_tmp(self):
        cats = _make_catalogs()
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = os.path.join(tmpdir, "in.csv")
            cache_path = os.path.join(tmpdir, "proc_dict.pkl")
            pandas.DataFrame({
                "id": ["s1"],
                "date": ["2020-01-01"],
                "lat": [-15.0],
                "long": [-45.0],
            }).to_csv(csv_path, index=False)
            opts = UserOptions([csv_path, "-r:100", "-c:P314C15L0R1"])

            with (
                mock.patch.object(
                    GeedarApp, "_batch_point_buffers",
                    side_effect=self._mock_batch_buffers,
                ),
                mock.patch("geedar_core.app.ee.Geometry", side_effect=_make_fake_ee_geometry_ctor()),
                mock.patch("geedar_core.app.pickle.dump", side_effect=lambda obj, f: f.write(b"ok")),
            ):
                GeedarApp(opts, cache_file=cache_path, **cats)

            self.assertTrue(os.path.isfile(cache_path))
            self.assertFalse(os.path.exists(cache_path + ".tmp"))


if __name__ == "__main__":
    unittest.main()
