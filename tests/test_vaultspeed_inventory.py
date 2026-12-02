import argparse
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import csv
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

import vaultspeed_inventory as inv


def fixture():
    def obj(name, oid, kind):
        return {'table_name': name, 'tab_dv_vs_id': oid, 'dv_vs_id': 10, 'object_type': kind}
    def view(name, alias, oid):
        return {'table_name': name, 'business_name': alias, 'tab_dv_business_view_id': oid,
                'bv_vs_id': 30, 'generate': True, 'tab_type_desc': 'Business View'}
    def member(status, original_id):
        return {'src_name': 'SOURCE', 'status': status, 'hub_table_name_orig': 'H_CHILD',
                'tab_src_dv_id_orig': original_id, 'tab_dv_id_orig': original_id + 1000,
                'hub_tab_elements_id': original_id + 2000}
    data = {
        'release': {'dv_id': 1, 'dv_vs_id': 10, 'vs_dv_number': '7', 'vs_dv_name': 'Release Seven', 'dv_name': 'Vault A'},
        'bv_release': {'dv_id': 1, 'dv_vs_id': 10, 'bv_vs_id': 30, 'bv_vs_name': 'init', 'bv_vs_number': 3},
        'parameters': [{'parameter_code': 'SCHEMA_FL', 'parameter_value': 'RDV'},
                       {'parameter_code': 'SCHEMA_BV', 'parameter_value': 'BDV'}],
        'catalog': [obj('H_GROUP', 100, 'Hubs'), obj('SH_CURRENT', 101, 'Satellites'),
                    obj('LAS_CROSS', 102, 'Links across sources'), obj('L_OLD', 103, 'Links'),
                    obj('R_NO_VIEW', 104, 'References')],
        'overview': [obj('H_GROUP', 100, 'Hubs'), obj('SH_SOURCE_NAME', 101, 'Satellites'),
                     obj('R_NO_VIEW', 104, 'References')],
        'views': [view('H_GROUP', 'H_ALIAS', 200), view('SH_CURRENT', 'SH_ALIAS', 201),
                  view('LAS_CROSS', 'view_LAS_CROSS', 202)],
        'groups': [{'dv_vs_id': 10, 'hub_group_id': 300, 'tab_dv_id': 400,
                    'hub_table_name': 'H_GROUP', 'hubs': [member('E', 501), member('D', 500)]}],
        'sources': [{'src_id': 2, 'src_name': 'SOURCE'}],
        'source_releases': [{'dv_vs_id': 10, 'src_id': 2, 'src_vs_id': 20}],
        'adjacency': [{'dv_vs_id': 10, 'bv_vs_id': 30, 'tab_dv_vs_id': 100,
                       'droplist': [{'adjacent_hub_tab_dv_vs_id': 100, 'adjacent_link_tab_dv_vs_id': 102}]}],
        'object_types': [{'tab_type_id': i, 'tab_type': code, 'tab_type_desc': kind,
                          'layer_type_short_name': layer} for i, code, kind, layer in
                         [(2, 'HUB', 'Hubs', 'FL'), (3, 'SAT', 'Satellites', 'FL'),
                          (4, 'LNK', 'Links', 'FL'), (42, 'REF', 'References', 'FL'),
                          (53, 'LNA', 'Links across sources', 'BV'),
                          (54, 'LAS', 'Satellites on Links across sources', 'BV'), (55, 'LAS_TEMP', None, 'BV'),
                          (45, 'BVLWT', None, 'FMC'), (57, 'BVLCI', None, 'FMC'), (58, 'DVLCI', None, 'FMC'),
                          (61, 'FMCH', None, 'FMC'), (76, 'FMCOH', None, 'FMC')]],
    }
    hubs = [{'tab_src_dv_id': 501, 'table_name': 'H_CHILD', 'tab_src_dv_vs_id': 600,
             'src_table_name': 'SPLIT_CHILD', 'src_vs_id': 20}]
    for row in data['overview']:
        row['tab_src_dv_vs_id'] = row.pop('tab_dv_vs_id') + 1000
    return data, hubs


class FakeAPI:
    def __init__(self, hubs):
        self.hubs = hubs

    def get(self, path, paginated=True):
        if path != '/source/release/20/hubs/2':
            raise AssertionError(path)
        return self.hubs


def arguments():
    return argparse.Namespace(dv_id=1, database='TargetDb', bdv_database=None,
                              rdv_schema=None, bdv_schema=None)


def project_parameters(**overrides):
    values = {'SCHEMA_FMC': 'FMC_S', 'TEMP_TABLE_PREFIX': 'TMP', 'TEMP_TABLE_SUFFIX': None,
              'LOAD_CYCLE_INFO_TABLE_NAME': 'LCI_T', 'FMC_BV_LOADING_WINDOW_TABLE_NAME': 'BV_LW_T',
              'FMC_LOADING_HIST_TABLE_NAME': 'HIST_T', 'FMC_OBJECT_LOADING_HIST_TABLE_NAME': 'OBJ_HIST_T',
              'FMC_LOADING_WINDOW_TABLE_NAME': 'LW_T'}
    values.update(overrides)
    return [{'parameter_code': k, 'parameter_value': v} for k, v in values.items()]


def system_parameters(use_fmc='Y'):
    return [{'parameter_code': 'USE_FMC', 'parameter_value': use_fmc}]


DV_HELPER_PARAMETERS = [{'parameter_code': 'FMC_TYPE', 'parameter_value': 'Airflow'},
                        {'parameter_code': 'STORE_TEMP_IN_STAGING', 'parameter_value': 'Y'}]


def save_snapshot(path, data, hubs):
    routes = {
        '/projects': [{'project_id': 5, 'project_name': 'Project A'}],
        '/data-vaults': [{'project_id': 99, 'dv_name': 'Vault A', 'dv_id': 2},
                         {'project_id': 5, 'dv_name': 'Vault A', 'dv_id': 1}],
        '/data-vault/1/releases': [data['release']],
        '/data-vaults/1/business-vaults/releases': [data['bv_release']],
        '/parameters/10/data-vault': data['parameters'] + [dict(r) for r in DV_HELPER_PARAMETERS],
        '/parameters/10/project': project_parameters(),
        '/parameters/10/system': system_parameters(),
        '/metadata/object-types': data['object_types'],
        '/data-vaults/release/10/objects': data['catalog'],
        '/data-vault/10/overview/objects': data['overview'],
        '/business-vault/30/business-views': data['views'],
        '/business-vault/30/adjacent-hubs': data['adjacency'],
        '/data-vault/10/hub-groups': data['groups'],
        '/sources': data['sources'],
        '/data-vault/10/sources': data['source_releases'],
        '/source/release/20/hubs/2': hubs,
        '/parameters/10/source': [
            {'src_name': 'SOURCE', 'parameter_code': 'SCHEMA_CDC', 'parameter_value': 'LAND.SOURCE'},
            {'src_name': 'SOURCE', 'parameter_code': 'SCHEMA_INI', 'parameter_value': 'SOURCE_INI'},
            {'src_name': 'SOURCE', 'parameter_code': 'SCHEMA_STG', 'parameter_value': 'SOURCE_STG'}],
        '/source/release/20/objects': [{'table_name': 'SPLIT_CHILD', 'table_name_src': 'CHILD_TABLE'}],
        '/source/release/20/hubs/3': [],
        '/source/release/20/hubs/4': [],
        '/source/release/20/hubs/42': [],
    }
    path.mkdir()
    entries = {}
    for i, (endpoint, value) in enumerate(routes.items()):
        payload = json.dumps(value).encode()
        filename = f'{i}.json'
        (path / filename).write_bytes(payload)
        entries[endpoint] = {'file': filename, 'sha256': inv.digest(payload)}
    (path / 'snapshot.json').write_text(json.dumps({'base_url': 'https://example.invalid/api', 'endpoints': entries}))


class MappingTests(unittest.TestCase):
    def setUp(self):
        self.data, self.hubs = fixture()
        self.args = arguments()

    def build(self):
        return inv.transform(FakeAPI(self.hubs), self.data, self.args)

    def test_physical_layer_and_alias_identity(self):
        result = self.build()
        objects = {(r['schema_name'], r['object_name']): r for r in result['objects']}
        self.assertEqual(len(objects), 7)
        self.assertNotIn(('RDV', 'H_CHILD'), objects)
        self.assertNotIn(('RDV', 'LAS_CROSS'), objects)
        self.assertEqual(objects['BDV', 'LAS_CROSS']['object_type'], 'BASE TABLE')
        alias = objects['BDV', 'VIEW_LAS_CROSS']  # business name view_LAS_CROSS, uppercased like the ETL
        self.assertEqual((alias['object_type'], alias['underlying_schema']), ('VIEW', 'BDV'))
        self.assertEqual(objects['RDV', 'H_GROUP']['database_name'], 'TargetDb')

    def test_overview_source_name_is_not_a_physical_expectation(self):
        result = self.build()
        names = {r['object_name'] for r in result['objects']}
        self.assertNotIn('SH_SOURCE_NAME', names)
        self.assertIn('SH_CURRENT', names)
        self.assertEqual(result['overview_variants'][0]['table_name'], 'SH_SOURCE_NAME')

    def test_disabled_alias_does_not_remove_underlying_table(self):
        self.data['views'][1]['generate'] = False
        names = {r['object_name'] for r in self.build()['objects']}
        self.assertIn('SH_CURRENT', names)
        self.assertNotIn('SH_ALIAS', names)

    def test_current_table_without_business_view_is_retained(self):
        self.assertIn('R_NO_VIEW', {r['object_name'] for r in self.build()['objects']})

    def test_historical_catalog_record_is_review_only(self):
        result = self.build()
        self.assertNotIn('L_OLD', {r['object_name'] for r in result['objects']})
        self.assertEqual(result['review'][0]['object_name'], 'L_OLD')

    def test_group_members_with_same_name_keep_status_and_identity(self):
        members = self.build()['members']
        self.assertEqual(len(members), 2)
        self.assertEqual(members[0]['resolution'], 'exact_id_match')
        self.assertEqual(members[1]['resolution'], 'no_current_source_hub_match')
        self.assertNotEqual(members[0]['tab_src_dv_id_orig'], members[1]['tab_src_dv_id_orig'])

    def test_new_member_and_new_overview_object_count_as_current(self):
        self.data['groups'][0]['hubs'][0]['status'] = 'N'  # new in this release, like E
        self.data['overview'][2]['status'] = 'N'  # R_NO_VIEW
        result = self.build()
        self.assertEqual([m['status'] for m in result['members']], ['N', 'D'])
        self.assertIn('R_NO_VIEW', {r['object_name'] for r in result['objects']})
        self.assertFalse([r for r in result['review'] if r['category'] == 'overview_status'])

    def test_unknown_member_status_aborts(self):
        self.data['groups'][0]['hubs'][0]['status'] = 'X'
        with self.assertRaisesRegex(inv.InventoryError, "'X'"):
            self.build()

    def test_unresolved_E_member_aborts(self):
        self.hubs.clear()
        with self.assertRaises(inv.InventoryError):
            self.build()

    def test_wrong_source_release_aborts(self):
        self.hubs[0]['src_vs_id'] = 999
        with self.assertRaises(inv.InventoryError):
            self.build()

    def test_alias_collision_aborts(self):
        self.data['views'][1]['business_name'] = 'H_ALIAS'
        with self.assertRaises(inv.InventoryError):
            self.build()

    def test_unknown_current_type_aborts(self):
        self.data['object_types'] = self.data['object_types'][1:]
        with self.assertRaises(inv.InventoryError):
            self.build()

    def test_separate_bdv_database_and_schema(self):
        self.args.bdv_database, self.args.bdv_schema = 'BusinessDb', 'MixedCase'
        for row in self.build()['objects']:
            if row['layer'] == 'BDV':
                self.assertEqual((row['database_name'], row['schema_name']), ('BusinessDb', 'MixedCase'))

    def test_cross_source_dependency_uses_bdv_schema(self):
        edges = self.build()['dependencies']
        edge = next(e for e in edges if e['relationship'] == 'link_references_hub')
        self.assertEqual((edge['parent_schema'], edge['dependent_schema']), ('RDV', 'BDV'))

    def test_relationships_carry_ids_of_both_ends(self):
        edges = {(e['parent_object'], e['dependent_object']): e for e in self.build()['dependencies']}
        view = edges[('H_GROUP', 'H_ALIAS')]
        self.assertEqual(view['relationship'], 'business_view_of')
        self.assertEqual((view['parent_tab_dv_vs_id'], view['parent_tab_dv_business_view_id']), (100, ''))
        self.assertEqual((view['dependent_tab_dv_vs_id'], view['dependent_tab_dv_business_view_id']), (100, 200))
        link = edges[('H_GROUP', 'LAS_CROSS')]
        self.assertEqual((link['parent_tab_dv_vs_id'], link['dependent_tab_dv_vs_id']), (100, 102))

    def test_base_tables_list_their_bdv_views(self):
        rows = {r['object_name']: r for r in self.build()['objects']}
        self.assertEqual(rows['H_GROUP']['bdv_view_names'], 'H_ALIAS')
        self.assertEqual(rows['R_NO_VIEW']['bdv_view_names'], '')
        self.assertEqual(rows['LAS_CROSS']['bdv_view_names'], 'VIEW_LAS_CROSS')
        self.assertEqual(rows['H_ALIAS']['bdv_view_names'], '')  # views themselves leave it blank

    def test_group_members_carry_the_group_hub_object_id(self):
        members = self.build()['members']
        self.assertTrue(all(m['tab_dv_vs_id'] == m['group_tab_dv_vs_id'] == 100 for m in members))

    def test_blocked_object_with_generated_view_is_reviewed_not_fatal(self):
        self.data['overview'][0]['status'] = 'D'  # H_GROUP, which has the generated view H_ALIAS
        self.data['groups'] = []
        result = self.build()
        names = {r['object_name'] for r in result['objects']}
        self.assertFalse({'H_GROUP', 'H_ALIAS'} & names)
        categories = {(r['category'], r['object_name']) for r in result['review']}
        self.assertIn(('blocked_object_with_generated_view', 'H_GROUP'), categories)
        self.assertIn(('business_view_on_blocked_object', 'H_ALIAS'), categories)

    def test_optional_database_leaves_names_blank(self):
        self.args.database = None
        result = self.build()
        self.assertTrue(all(r['database_name'] == '' for r in result['objects']))
        self.assertTrue(all(r['underlying_database'] == '' for r in result['objects']))
        self.assertTrue(all(r['parent_database'] == r['dependent_database'] == ''
                            for r in result['dependencies']))


class DerivedObjectTests(unittest.TestCase):
    def setUp(self):
        self.data, self.hubs = fixture()
        self.data['catalog'].append({'table_name': 'SLAS_CROSS_SRC', 'tab_dv_vs_id': 105, 'dv_vs_id': 10,
                                     'object_type': 'Satellites on Links across sources'})
        self.data['views'].append({'table_name': 'SLAS_CROSS_SRC', 'business_name': 'V_SLAS', 'bv_vs_id': 30,
                                   'tab_dv_business_view_id': 203, 'generate': True, 'tab_type_desc': 'Business View'})
        self.data['parameters'] += [dict(r) for r in DV_HELPER_PARAMETERS]
        self.data['project_parameters'] = project_parameters()
        self.data['system_parameters'] = system_parameters()
        self.args = arguments()

    def build(self):
        result = inv.transform(FakeAPI(self.hubs), self.data, self.args)
        return result, {(r['schema_name'], r['object_name']): r for r in result['objects']}

    def test_las_temp_table_in_bv_schema(self):
        result, rows = self.build()
        temp = rows['BDV', 'TMP_SLAS_CROSS_SRC']
        self.assertEqual((temp['vaultspeed_type'], temp['basis_type']), ('LAS_TEMP', 'parameter_rule'))
        self.assertNotIn(('BDV', 'TMP_LAS_CROSS'), rows)  # links across sources get no temp table
        self.assertEqual(rows['RDV', 'H_GROUP']['basis_type'], 'api_metadata')
        self.assertIn('load_temp_table_of', {e['relationship'] for e in result['dependencies']})
        self.assertEqual(result['counts']['bdv_las_temp_tables'], 1)

    def test_fmc_tables_named_from_parameters(self):
        result, rows = self.build()
        fmc = sorted(name for schema, name in rows if schema == 'FMC_S')
        self.assertEqual(fmc, ['BV_LW_T', 'DV_LCI_T', 'HIST_T', 'LCI_T', 'OBJ_HIST_T'])  # no LW_T
        self.assertTrue(all(rows['FMC_S', n]['layer'] == 'FMC' for n in fmc))
        self.assertEqual(result['schemas']['FMC'], 'FMC_S')
        self.assertFalse([r for r in result['review'] if r['category'] == 'unverified_configuration'])

    def test_fmc_disabled_and_unverified_settings_are_reported(self):
        self.data['system_parameters'] = system_parameters('N')
        self.data['parameters'][-1]['parameter_value'] = 'N'  # STORE_TEMP_IN_STAGING
        result, rows = self.build()
        self.assertFalse([k for k in rows if k[0] == 'FMC_S'])
        flagged = {r['object_name'] for r in result['review'] if r['category'] == 'unverified_configuration'}
        self.assertEqual(flagged, {'USE_FMC', 'STORE_TEMP_IN_STAGING'})

    def test_skipped_without_project_parameters(self):
        self.data['project_parameters'] = None
        result, rows = self.build()
        self.assertTrue(all(r['basis_type'] == 'api_metadata' for r in result['objects']))


class RouteAPI:
    def __init__(self, routes):
        self.routes = routes

    def get(self, path, paginated=True):
        if path not in self.routes:
            raise AssertionError(path)
        return self.routes[path]

    def get_many(self, paths, paginated=True):
        return {p: self.get(p) for p in paths}


def lineage_fixture():
    """One source release exercising every lineage rule."""
    def obj(name, oid, kind, short, releases):
        return {'table_name': name, 'tab_dv_vs_id': oid, 'dv_vs_id': 10, 'object_type': kind,
                'table_short_name': short, 'src_vs_ids': releases}
    def ov(name, kind, sid):
        return {'table_name': name, 'object_type': kind, 'dv_vs_id': 10, 'status': None, 'tab_src_dv_vs_id': sid}
    def view(name, oid):
        return {'table_name': name, 'business_name': 'V_' + name, 'tab_dv_business_view_id': oid,
                'bv_vs_id': 30, 'generate': True, 'tab_type_desc': 'Business View'}
    def d(sid, dv_id, name, source_object):
        return {'tab_src_dv_vs_id': sid, 'tab_src_dv_id': dv_id, 'table_name': name,
                'src_table_name': source_object, 'src_vs_id': 20}
    def fk(*parent_ids):
        return [{'constraint_type': 'R', 'r_tab_src_dv_vs_id': p} for p in parent_ids]
    sat, hub, lnd = 'Satellites on Hubs', 'Hubs', 'Object Based Links'
    lna, las = 'Links across sources', 'Satellites on Links across sources'
    catalog = [obj('H_GROUP', 100, hub, 'GROUP', [20, 20]), obj('H_OTHER', 101, hub, 'OTHER', [20]),
               obj('SH_GROUP_SRC', 102, sat, 'GROUP', [20]), obj('SH_B_A_SRC', 103, sat, 'B', [20]),
               obj('LOBJ_X', 104, lnd, 'X', [20, 20]), obj('LAS_OTHER_GROUP', 105, lna, 'OG', [20]),
               obj('SLAS_OTHER_GROUP_SRC', 106, las, 'OG', [20])]
    data = {
        'release': {'dv_id': 1, 'dv_vs_id': 10}, 'bv_release': {'bv_vs_id': 30},
        'parameters': [{'parameter_code': 'SCHEMA_FL', 'parameter_value': 'RDV'},
                       {'parameter_code': 'SCHEMA_BV', 'parameter_value': 'BDV'}],
        'catalog': catalog,
        'overview': [ov('H_GROUP', hub, 700), ov('H_OTHER', hub, 701), ov('SH_CHILD_SRC', sat, 702),
                     ov('SH_A_B_SRC', sat, 703), ov('LOBJ_X', lnd, 704)],
        'views': [view(o['table_name'], 200 + i) for i, o in enumerate(catalog)],
        'groups': [{'dv_vs_id': 10, 'hub_group_id': 1, 'tab_dv_id': 2, 'hub_table_name': 'H_GROUP', 'hubs': [
            {'src_name': 'SRC', 'status': 'E', 'hub_table_name_orig': n, 'tab_src_dv_id_orig': i,
             'tab_dv_id_orig': i, 'hub_tab_elements_id': i} for n, i in (('H_GROUP_A', 501), ('H_CHILD', 502))]}],
        'sources': [{'src_id': 2, 'src_name': 'SRC'}],
        'source_releases': [{'dv_vs_id': 10, 'src_id': 2, 'src_vs_id': 20}],
        'adjacency': [{'dv_vs_id': 10, 'bv_vs_id': 30, 'tab_dv_vs_id': 101,
                       'droplist': [{'adjacent_hub_tab_dv_vs_id': 100, 'adjacent_link_tab_dv_vs_id': 105}]}],
        'object_types': [{'tab_type_id': i, 'tab_type': code, 'tab_type_desc': kind, 'layer_type_short_name': layer}
                         for i, code, kind, layer in [(2, 'HUB', hub, 'FL'), (3, 'SAT', sat, 'FL'),
                                                      (6, 'LND', lnd, 'FL'), (53, 'LNA', lna, 'BV'),
                                                      (54, 'LAS', las, 'BV')]],
    }
    hubs = [d(700, 501, 'H_GROUP_A', 'OBJ_A'), d(707, 502, 'H_CHILD', 'OBJ_B'), d(701, 503, 'H_OTHER', 'OBJ_C')]
    routes = {
        '/source/release/20/hubs/2': hubs,
        '/source/release/20/hubs/3': [d(702, 504, 'SH_CHILD_SRC', 'OBJ_B'), d(703, 505, 'SH_A_B_SRC', 'OBJ_C')],
        '/source/release/20/hubs/6': [d(704, 506, 'LOBJ_X', 'OBJ_D'), d(705, 507, 'LOBJ_Y', 'OBJ_E')],
        '/source/release/20/objects': [{'table_name': n, 'table_name_src': t} for n, t in
                                       (('OBJ_A', 'T_A'), ('OBJ_B', 'T_A'), ('OBJ_C', 'T_C'),
                                        ('OBJ_D', 'T_D'), ('OBJ_E', 'T_E'))],
        '/parameters/10/source': [{'src_name': 'SRC', 'parameter_code': c, 'parameter_value': v} for c, v in
                                  (('SCHEMA_CDC', 'LAND.SRC'), ('SCHEMA_INI', 'SRC_INI'), ('SCHEMA_STG', 'SRC_STG'))],
        '/source/sdvv/relationships/704': fk(700, 701),
        '/source/sdvv/relationships/705': fk(707, 701),
        '/source/sdvv/relationships/702': fk(707),
        '/source/sdvv/relationships/703': fk(701),
        '/parameters/10/project': naming_parameters(),
    }
    return data, routes


# Table prefixes as a customer sets them (VaultSpeed defaults would be HUB, SAT, LND, LNA, LAS).
CUSTOMER_PREFIXES = {'HUB': 'H', 'SAT': 'SH', 'LND': 'LOBJ', 'LNA': 'LAS', 'LAS': 'SLAS'}


def naming_parameters(prefixes=None):
    rows = []
    for code, prefix in (prefixes or CUSTOMER_PREFIXES).items():
        rows += [{'parameter_code': f'{code}_TABLE_PREFIX', 'parameter_value': prefix or None},
                 {'parameter_code': f'{code}_TABLE_SUFFIX', 'parameter_value': None}]
    return rows


def rename_prefixes(value, mapping):
    """Copy of a fixture with every name carrying an old prefix renamed to the new prefix."""
    if isinstance(value, dict):
        return {k: rename_prefixes(v, mapping) for k, v in value.items()}
    if isinstance(value, list):
        return [rename_prefixes(v, mapping) for v in value]
    if isinstance(value, str):
        for old, new in mapping.items():
            if value.startswith(old + '_'):
                return (f'{new}_' if new else '') + value[len(old) + 1:]
    return value


class LineageTests(unittest.TestCase):
    def build(self):
        data, routes = lineage_fixture()
        api = RouteAPI(routes)
        result = inv.transform(api, data, argparse.Namespace(dv_id=1, database=None, bdv_database=None,
                                                            rdv_schema=None, bdv_schema=None))
        lineage = inv.source_lineage(api, data, result)
        return {r['object_name']: r for r in result['objects']}, lineage, result

    def test_every_rule_resolves_without_review(self):
        rows, lineage, result = self.build()
        self.assertEqual(lineage['counts']['resolved_definitions'], lineage['counts']['source_definitions'])
        self.assertEqual(lineage['counts']['resolution_rules'], {
            'hub_group_member': 2, 'overview_id': 2, 'overview_id_name_tokens': 1,
            'link_member_hub_set': 1, 'satellite_parent': 1})
        self.assertFalse([r for r in result['review'] if r['category'] != 'release_object_not_generated'])

    def test_satellite_of_rows_join_to_expected_objects(self):
        rows, lineage, result = self.build()
        sats = {r['dependent_object']: r for r in result['dependencies'] if r['relationship'] == 'satellite_of'}
        self.assertEqual({k: v['parent_object'] for k, v in sats.items()},
                         {'SH_GROUP_SRC': 'H_GROUP', 'SH_B_A_SRC': 'H_OTHER', 'SLAS_OTHER_GROUP_SRC': 'LAS_OTHER_GROUP'})
        self.assertEqual(sats['SH_B_A_SRC']['parent_tab_dv_vs_id'], 101)
        self.assertEqual(sats['SH_B_A_SRC']['dependent_tab_dv_vs_id'], 103)
        self.assertEqual(lineage['counts']['satellite_of'], 3)
        self.assertEqual(lineage['counts']['satellites_without_parent'], 0)

    def test_ambiguous_satellite_parent_goes_to_review(self):
        data, routes = lineage_fixture()
        routes['/source/sdvv/relationships/703'] = [{'constraint_type': 'R', 'r_tab_src_dv_vs_id': p} for p in (701, 700)]
        api = RouteAPI(routes)
        result = inv.transform(api, data, argparse.Namespace(dv_id=1, database=None, bdv_database=None,
                                                            rdv_schema=None, bdv_schema=None))
        inv.source_lineage(api, data, result)
        review = [r for r in result['review'] if r['category'] == 'satellite_parent_ambiguous']
        self.assertEqual([r['object_name'] for r in review], ['SH_B_A_SRC'])
        self.assertNotIn('SH_B_A_SRC', {r['dependent_object'] for r in result['dependencies']
                                        if r['relationship'] == 'satellite_of'})

    def test_grouped_hub_lists_every_member_source(self):
        rows, _, _ = self.build()
        group = rows['H_GROUP']
        self.assertEqual(group['source_count'], 2)
        self.assertEqual(group['incr_source_objects'], 'LAND.SRC.T_A')  # two splits of one physical table
        self.assertEqual(group['init_source_objects'], 'SRC_INI.T_A')
        self.assertEqual(group['stg_objects'], 'SRC_STG.OBJ_A; SRC_STG.OBJ_B')
        self.assertEqual(rows['V_H_GROUP']['incr_source_objects'], group['incr_source_objects'])

    def test_satellites_links_and_cross_source_objects(self):
        rows, _, _ = self.build()
        self.assertEqual(rows['SH_GROUP_SRC']['stg_objects'], 'SRC_STG.OBJ_B')
        self.assertEqual(rows['SH_GROUP_SRC']['source_resolution'], 'satellite_parent')
        self.assertEqual(rows['SH_B_A_SRC']['incr_source_objects'], 'LAND.SRC.T_C')
        self.assertEqual(rows['LOBJ_X']['incr_source_objects'], 'LAND.SRC.T_D; LAND.SRC.T_E')
        self.assertEqual(rows['LAS_OTHER_GROUP']['incr_source_objects'], 'LAND.SRC.T_A; LAND.SRC.T_C')
        self.assertEqual(rows['LAS_OTHER_GROUP']['source_resolution'], 'inferred_cross_source_adjacent_hubs')
        self.assertEqual(rows['SLAS_OTHER_GROUP_SRC']['incr_source_objects'], rows['LAS_OTHER_GROUP']['incr_source_objects'])

    def test_ambiguous_candidates_stay_unresolved(self):
        data, routes = lineage_fixture()
        data['catalog'].append({'table_name': 'SH_GROUP_OTHER_SRC', 'tab_dv_vs_id': 107, 'dv_vs_id': 10,
                                'object_type': 'Satellites on Hubs', 'table_short_name': 'G', 'src_vs_ids': [20]})
        data['views'].append({'table_name': 'SH_GROUP_OTHER_SRC', 'business_name': 'V_X', 'tab_dv_business_view_id': 299,
                              'bv_vs_id': 30, 'generate': True, 'tab_type_desc': 'Business View'})
        api = RouteAPI(routes)
        result = inv.transform(api, data, argparse.Namespace(dv_id=1, database=None, bdv_database=None,
                                                            rdv_schema=None, bdv_schema=None))
        inv.source_lineage(api, data, result)
        categories = Counter(r['category'] for r in result['review'])
        self.assertEqual(categories['unresolved_source_definition'], 1)
        rows = {r['object_name']: r for r in result['objects']}
        self.assertEqual(rows['SH_GROUP_SRC']['source_resolution'], 'unresolved')


class NamingParameterTests(unittest.TestCase):
    def test_affixes_distinguish_blank_from_absent(self):
        affixes = inv.table_affixes(naming_parameters({'HUB': 'H', 'SAT': ''}) +
                                    [{'parameter_code': 'SAT_TABLE_SUFFIX', 'parameter_value': None},
                                     {'parameter_code': 'LNK_TABLE_SUFFIX', 'parameter_value': 'X'}])
        self.assertEqual(affixes['HUB'], ('H', ''))
        self.assertEqual(affixes['SAT'], ('', ''))
        self.assertNotIn('LNK', affixes)  # suffix alone does not define the prefix

    def test_conflicting_prefix_values_stop_the_run(self):
        rows = naming_parameters({'HUB': 'H'}) + [{'parameter_code': 'HUB_TABLE_PREFIX', 'parameter_value': 'HUB'}]
        with self.assertRaises(inv.InventoryError):
            inv.table_affixes(rows)

    def lineage_with_prefixes(self, prefixes):
        data, routes = lineage_fixture()
        mapping = {CUSTOMER_PREFIXES[code]: prefix for code, prefix in prefixes.items()}
        data, routes = rename_prefixes(data, mapping), rename_prefixes(routes, mapping)
        routes['/parameters/10/project'] = naming_parameters(prefixes)
        api = RouteAPI(routes)
        result = inv.transform(api, data, argparse.Namespace(dv_id=1, database=None, bdv_database=None,
                                                            rdv_schema=None, bdv_schema=None))
        return inv.source_lineage(api, data, result), {r['object_name']: r for r in result['objects']}

    def test_multi_token_and_empty_prefixes_resolve_like_single_token_ones(self):
        expected = {'hub_group_member': 2, 'overview_id': 2, 'overview_id_name_tokens': 1,
                    'link_member_hub_set': 1, 'satellite_parent': 1}
        for prefixes, las_name in (
                ({'HUB': 'HUB_T', 'SAT': 'SAT_T', 'LND': 'LND_T', 'LNA': 'LNA_T', 'LAS': 'LAS_T'},
                 'LAS_T_OTHER_GROUP_SRC'),
                ({'HUB': '', 'SAT': '', 'LND': '', 'LNA': '', 'LAS': ''}, 'OTHER_GROUP_SRC')):
            with self.subTest(prefixes=prefixes):
                lineage, rows = self.lineage_with_prefixes(prefixes)
                self.assertEqual(lineage['counts']['resolution_rules'], expected)
                self.assertEqual(rows[las_name]['source_resolution'], 'inferred_cross_source_parent_link')

    def test_unknown_prefix_leaves_name_rules_unresolved(self):
        data, routes = lineage_fixture()
        routes['/parameters/10/project'] = [r for r in naming_parameters() if not r['parameter_code'].startswith('SAT_')]
        api = RouteAPI(routes)
        result = inv.transform(api, data, argparse.Namespace(dv_id=1, database=None, bdv_database=None,
                                                            rdv_schema=None, bdv_schema=None))
        lineage = inv.source_lineage(api, data, result)
        self.assertNotIn('satellite_parent', lineage['counts']['resolution_rules'])
        self.assertNotIn('overview_id_name_tokens', lineage['counts']['resolution_rules'])
        self.assertEqual(Counter(r['category'] for r in result['review'])['unresolved_source_definition'], 2)


class ReleaseHistoryTests(unittest.TestCase):
    """Three releases numbered as text ('2' < '10' < '10.1'); release '10' is selected."""
    def build(self, ids=None, extra_routes=None, members=(), project_parameters=None, extra_expected=()):
        hub, sat = 'Hubs', 'Satellites on Hubs'
        def obj(name, oid, kind=hub):
            return {'table_name': name, 'tab_dv_vs_id': oid, 'object_type': kind}
        def view(name, oid, generate=True):
            return {'table_name': name, 'business_name': name.lower(), 'tab_dv_business_view_id': oid,
                    'generate': generate, 'tab_type_desc': 'Business View Hubs'}
        releases = [{'dv_id': 1, 'dv_vs_id': 12, 'vs_dv_number': '10.1'},
                    {'dv_id': 1, 'dv_vs_id': 10, 'vs_dv_number': '2'},
                    {'dv_id': 1, 'dv_vs_id': 11, 'vs_dv_number': '10'}]
        routes = {
            '/data-vault/1/releases': releases,
            '/data-vaults/1/business-vaults/releases': [{'bv_vs_id': 20, 'dv_vs_id': 10}, {'bv_vs_id': 21, 'dv_vs_id': 11},
                                                        {'bv_vs_id': 99, 'dv_vs_id': 500}],  # other vault's release
            '/data-vaults/release/10/objects': [obj('H_KEEP', 1), obj('H_OLD', 2), obj('SH_GONE', 3, sat)],
            '/data-vaults/release/11/objects': [obj('H_KEEP', 4), obj('H_NOT_GENERATED', 5)],
            '/data-vaults/release/12/objects': [obj('H_KEEP', 6), obj('H_NEW', 7)],
            '/business-vault/20/business-views': [view('H_OLD_VIEW', 30), view('H_DISABLED', 31, generate=False)],
            '/business-vault/21/business-views': [view('H_KEEP_VIEW', 32)],
        }
        routes.update(extra_routes or {})
        data = {'release': releases[2], 'object_ids': ids, 'project_parameters': project_parameters, 'object_types': [
            {'tab_type_id': 2, 'tab_type': 'HUB', 'tab_type_desc': hub, 'layer_type_short_name': 'FL'},
            {'tab_type_id': 3, 'tab_type': 'SAT', 'tab_type_desc': sat, 'layer_type_short_name': 'FL'}]}
        expected = [{'schema_name': 'RDV', 'object_name': 'H_KEEP', 'object_type': 'BASE TABLE', 'layer': 'RDV',
                     'vaultspeed_type': hub, 'tab_dv_id': 900 if ids else ''},
                    {'schema_name': 'BDV', 'object_name': 'H_KEEP_VIEW', 'object_type': 'VIEW', 'layer': 'BDV',
                     'vaultspeed_type': 'Business View Hubs'},
                    {'schema_name': 'FMC', 'object_name': 'LOAD_CYCLE_INFO', 'object_type': 'BASE TABLE',
                     'layer': 'FMC', 'vaultspeed_type': 'BVLCI'}]
        expected += [{'schema_name': 'RDV', 'object_name': n, 'object_type': 'BASE TABLE', 'layer': 'RDV',
                      'vaultspeed_type': sat, 'tab_dv_id': ''} for n in extra_expected]
        result = {'objects': expected, 'members': list(members), 'schemas': {'RDV': 'RDV', 'BDV': 'BDV', 'FMC': 'FMC'}}
        history = inv.release_history(RouteAPI(routes), data, result)
        return history, {(r['schema_name'], r['object_name']): r for r in history['rows']}

    def test_status_against_selected_release(self):
        history, rows = self.build()
        status = {k: r['history_status'] for k, r in rows.items()}
        self.assertEqual(status, {
            ('RDV', 'H_KEEP'): 'expected', ('BDV', 'H_KEEP_VIEW'): 'expected', ('FMC', 'LOAD_CYCLE_INFO'): 'expected',
            ('RDV', 'H_NOT_GENERATED'): 'in_release_not_expected',
            ('RDV', 'H_OLD'): 'absent_seen_in_earlier_release', ('RDV', 'SH_GONE'): 'absent_seen_in_earlier_release',
            ('BDV', 'H_OLD_VIEW'): 'absent_seen_in_earlier_release',
            ('RDV', 'H_NEW'): 'absent_seen_in_later_release_only'})
        self.assertEqual(history['counts']['releases'], 3)
        self.assertEqual(history['counts']['bv_releases'], 2)

    def test_stable_ids_mark_renamed_and_retired_hubs(self):
        current = {'H_KEEP': {'tab_dv_id': 900, 'status': 'E', 'type': 'HUB'},
                   'H_RETIRED': {'tab_dv_id': 902, 'status': 'D', 'type': 'HUB'}}
        # H_OLD was last seen in release '2' (dv_vs_id 10) under the id H_KEEP has now.
        older = {'/data-vault/10/hubs': [{'hub_table_name': 'H_OLD', 'tab_dv_id': 900, 'status': 'E'}],
                 '/data-vault/10/naming/lnks': [], '/data-vault/10/naming/lnds': [],
                 '/data-vault/10/naming/nhls': [], '/data-vault/10/hub-groups': []}
        history, rows = self.build(current, older)
        self.assertEqual((rows[('RDV', 'H_OLD')]['history_status'], rows[('RDV', 'H_OLD')]['related_object']),
                         ('renamed', 'H_KEEP'))
        self.assertEqual(rows[('RDV', 'H_OLD')]['tab_dv_id'], 900)
        retired = rows[('RDV', 'H_RETIRED')]
        self.assertEqual((retired['history_status'], retired['vaultspeed_type'], retired['release_count']),
                         ('retired_in_place', 'Hubs', 0))
        self.assertEqual(rows[('RDV', 'SH_GONE')]['history_status'], 'absent_seen_in_earlier_release')

    def test_merged_source_hubs_and_satellites_of_retired_hubs(self):
        current = {'H_KEEP': {'tab_dv_id': 900, 'status': 'E', 'type': 'HUB'},
                   'H_GO': {'tab_dv_id': 902, 'status': 'D', 'type': 'HUB'},
                   'H_GO_ON': {'tab_dv_id': 903, 'status': 'E', 'type': 'HUB'}}
        extra = {'/data-vaults/release/10/objects': [
            {'table_name': n, 'tab_dv_vs_id': i, 'object_type': t} for n, i, t in (
                ('H_KEEP', 1, 'Hubs'), ('H_OLD', 2, 'Hubs'), ('SH_GONE', 3, 'Satellites on Hubs'),
                ('SH_GO_SRC', 8, 'Satellites on Hubs'), ('SH_GO_ON_SRC', 9, 'Satellites on Hubs'))]}
        extra.update({f'/data-vault/10/{e}': [] for e in ('hubs', 'naming/lnks', 'naming/lnds', 'naming/nhls', 'hub-groups')})
        params = [{'parameter_code': f'{c}_TABLE_PREFIX', 'parameter_value': v} for c, v in (('HUB', 'H'), ('SAT', 'SH'))]
        history, rows = self.build(current, extra, members=[{'original_hub_name': 'H_OLD', 'group_hub_name': 'H_KEEP'}],
                                   project_parameters=params)
        self.assertEqual((rows[('RDV', 'H_OLD')]['history_status'], rows[('RDV', 'H_OLD')]['related_object']),
                         ('merged_into_group', 'H_KEEP'))
        self.assertEqual((rows[('RDV', 'SH_GO_SRC')]['history_status'], rows[('RDV', 'SH_GO_SRC')]['related_object']),
                         ('retired_in_place_inferred', 'H_GO'))
        # A current hub with a longer matching name owns the satellite, so it is not inferred retired.
        self.assertEqual(rows[('RDV', 'SH_GO_ON_SRC')]['history_status'], 'absent_seen_in_earlier_release')

    def test_satellites_of_renamed_hubs_are_inferred_from_the_new_name(self):
        current = {'H_KEEP': {'tab_dv_id': 900, 'status': 'E', 'type': 'HUB'}}
        extra = {'/data-vaults/release/10/objects': [
            {'table_name': n, 'tab_dv_vs_id': i, 'object_type': t} for n, i, t in (
                ('H_KEEP', 1, 'Hubs'), ('H_OLD', 2, 'Hubs'),
                ('SH_OLD_SRC', 3, 'Satellites on Hubs'), ('SH_OLD_GONE', 4, 'Satellites on Hubs'))]}
        extra.update({f'/data-vault/10/{e}': [] for e in ('naming/lnks', 'naming/lnds', 'naming/nhls', 'hub-groups')})
        extra['/data-vault/10/hubs'] = [{'hub_table_name': 'H_OLD', 'tab_dv_id': 900, 'status': 'E'}]
        params = [{'parameter_code': f'{c}_TABLE_PREFIX', 'parameter_value': v} for c, v in (('HUB', 'H'), ('SAT', 'SH'))]
        _, rows = self.build(current, extra, project_parameters=params, extra_expected=['SH_KEEP_SRC'])
        self.assertEqual((rows[('RDV', 'H_OLD')]['history_status'], rows[('RDV', 'H_OLD')]['related_object']),
                         ('renamed', 'H_KEEP'))
        self.assertEqual((rows[('RDV', 'SH_OLD_SRC')]['history_status'], rows[('RDV', 'SH_OLD_SRC')]['related_object']),
                         ('renamed_inferred', 'SH_KEEP_SRC'))
        # No current satellite named after the new hub: nothing to link, so it stays a removed object.
        self.assertEqual(rows[('RDV', 'SH_OLD_GONE')]['history_status'], 'absent_seen_in_earlier_release')

    def test_retired_hubs_and_links_go_to_review(self):
        data, hubs = fixture()
        data['object_ids'] = {'H_GROUP': {'tab_dv_id': 400, 'status': 'E', 'type': 'HUB'},
                              'H_GONE': {'tab_dv_id': 401, 'status': 'D', 'type': 'HUB'}}
        result = inv.transform(FakeAPI(hubs), data, arguments())
        retired = [r for r in result['review'] if r['category'] == 'retired_in_place']
        self.assertEqual([(r['object_name'], r['object_id']) for r in retired], [('H_GONE', 401)])
        rows = {r['object_name']: r for r in result['objects']}
        self.assertEqual((rows['H_GROUP']['tab_dv_id'], rows['H_ALIAS']['tab_dv_id']), (400, 400))

    def test_releases_are_ordered_numerically_not_as_text(self):
        _, rows = self.build()
        keep = rows[('RDV', 'H_KEEP')]
        self.assertEqual((keep['first_release'], keep['last_release'], keep['release_count']), ('2', '10.1', 3))
        self.assertEqual((keep['last_dv_vs_id'], keep['last_object_id']), (12, 6))
        self.assertEqual(rows[('RDV', 'H_OLD')]['last_release'], '2')
        self.assertEqual(rows[('FMC', 'LOAD_CYCLE_INFO')]['first_release'], '')  # derived; not in any catalog

    def test_views_use_uppercased_business_names_and_skip_disabled_ones(self):
        _, rows = self.build()
        self.assertIn(('BDV', 'H_OLD_VIEW'), rows)
        self.assertNotIn(('BDV', 'H_DISABLED'), rows)


class DeltaGenerationTests(unittest.TestCase):
    def test_delta_generations_of_the_project_confirm_backup_suffixes(self):
        records = [
            {'generation_id': 3464, 'deploy_type': 'COMP', 'dv_id': 1, 'dv_name': 'VAULT_DEV', 'project_id': 23,
             'generation_time': '2026-10-27T18:04:17Z', 'delta_indentifier': 809, 'generation_info': 'R1 to R2'},
            {'generation_id': 535, 'deploy_type': 'COMP', 'dv_id': 65, 'dv_name': 'VAULT_OLD', 'project_id': 23},
            {'generation_id': 3472, 'deploy_type': 'DDL', 'dv_id': 1, 'dv_name': 'VAULT_DEV', 'project_id': 23},
            {'generation_id': 12, 'deploy_type': 'COMP', 'dv_id': 7, 'dv_name': 'OTHER', 'project_id': 99}]
        data = {'release': {'dv_id': 1}, 'project': None}
        rows = inv.delta_generations(RouteAPI({'/generations': records}), data)
        self.assertEqual([(r['backup_suffix'], r['delta_data_vault_name']) for r in rows],
                         [('_V535', 'VAULT_OLD'), ('_V3464', 'VAULT_DEV')])
        self.assertEqual((rows[1]['delta_identifier'], rows[1]['generation_info']), (809, 'R1 to R2'))

    def test_snapshot_without_generations_is_optional(self):
        class Missing:
            def get(self, path, paginated=True):
                raise inv.InventoryError('missing')
        self.assertIsNone(inv.delta_generations(Missing(), {'release': {'dv_id': 1}}, optional=True))
        with self.assertRaises(inv.InventoryError):
            inv.delta_generations(Missing(), {'release': {'dv_id': 1}})


class CollectionTests(unittest.TestCase):
    def test_pagination_handles_server_cap_and_continues_until_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            api = inv.LiveAPI('https://example.invalid/api', 'not-a-secret', Path(tmp), page_size=2)
            calls = []
            def request(path, params):
                offset = json.loads(params['filter'])['skip']
                calls.append(offset)
                return [{'id': offset}] if offset < 3 else []
            api.request = request
            with redirect_stderr(io.StringIO()):
                self.assertEqual(len(api.get('/objects')), 3)
            self.assertEqual(calls, [0, 1, 2, 3])
            replay = inv.SnapshotAPI(Path(tmp))
            self.assertEqual(replay.get('/objects'), [{'id': 0}, {'id': 1}, {'id': 2}])

    def test_repeated_page_aborts(self):
        with tempfile.TemporaryDirectory() as tmp:
            api = inv.LiveAPI('https://example.invalid/api', 'not-a-secret', Path(tmp), page_size=2)
            api.request = lambda path, params: [{'id': 1}]
            with self.assertRaises(inv.InventoryError):
                api.get('/objects')

    def test_modified_snapshot_aborts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'snapshot'
            data, hubs = fixture()
            save_snapshot(root, data, hubs)
            index = json.loads((root / 'snapshot.json').read_text())
            filename = index['endpoints']['/data-vault/1/releases']['file']
            (root / filename).write_text('[]')
            with self.assertRaises(inv.InventoryError):
                inv.SnapshotAPI(root).get('/data-vault/1/releases')

    def test_cli_offline_publishes_complete_outputs_without_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data, hubs = fixture()
            save_snapshot(root / 'snapshot', data, hubs)
            args = ['--dv-id', '1', '--release-number', '7', '--database', 'DB',
                    '--snapshot-dir', str(root / 'snapshot'), '--out', str(root / 'out')]
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(inv.main(args), 0)
                # Existing output cannot be silently replaced.
                self.assertEqual(inv.main(args), 1)
            manifest = json.loads((root / 'out/manifest.json').read_text())
            self.assertEqual(manifest['expected_objects'], 12)  # 7 modeled + 5 FMC tables
            self.assertEqual(manifest['counts']['fmc_tables'], 5)
            self.assertFalse(manifest['deployment_verified'])
            with (root / 'out/expected_objects.csv').open() as handle:
                rows = {r['object_name']: r for r in csv.DictReader(handle)}
            for name in ('H_GROUP', 'H_ALIAS'):
                self.assertEqual(rows[name]['incr_source_objects'], 'LAND.SOURCE.CHILD_TABLE')
                self.assertEqual(rows[name]['init_source_objects'], 'SOURCE_INI.CHILD_TABLE')
                self.assertEqual(rows[name]['stg_objects'], 'SOURCE_STG.SPLIT_CHILD')
            self.assertTrue((root / 'out/object_sources.csv').exists())
            # Older snapshots without lineage endpoints replay with --no-source-lineage only.
            older = [a for a in args if a != str(root / 'out')] + [str(root / 'older')]
            index = json.loads((root / 'snapshot/snapshot.json').read_text())
            del index['endpoints']['/parameters/10/source']
            del index['endpoints']['/parameters/10/project']
            del index['endpoints']['/parameters/10/system']
            (root / 'snapshot/snapshot.json').write_text(json.dumps(index))
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(inv.main(older), 1)
                self.assertEqual(inv.main(older + ['--no-source-lineage']), 1)
                self.assertEqual(inv.main(older + ['--no-source-lineage', '--no-derived-objects']), 0)
            with (root / 'older/expected_objects.csv').open() as handle:
                self.assertTrue(all(r['incr_source_objects'] == '' for r in csv.DictReader(handle)))
            self.assertFalse((root / 'older/object_sources.csv').exists())
            for filename, checksum in manifest['file_sha256'].items():
                self.assertEqual(inv.digest((root / 'out' / filename).read_bytes()), checksum)

    def test_every_csv_leads_with_release_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data, hubs = fixture()
            save_snapshot(root / 'snapshot', data, hubs)
            args = ['--dv-id', '1', '--release-number', '7', '--database', 'DB',
                    '--snapshot-dir', str(root / 'snapshot'), '--out', str(root / 'out')]
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(inv.main(args), 0)
            context = ['Vault A', '1', '7', '10', 'init', '3', '30']
            for path in (root / 'out').glob('*.csv'):
                with path.open() as handle:
                    reader = csv.reader(handle)
                    header = next(reader)
                    if path.name == 'field_dictionary.csv':
                        self.assertEqual(header, inv.FIELD_FIELDS)
                        continue
                    self.assertEqual(header[:7], inv.CONTEXT_FIELDS, path.name)
                    self.assertEqual(len(header), len(set(header)), path.name)
                    for row in reader:
                        self.assertEqual(row[:7], context, path.name)
            with (root / 'out/field_dictionary.csv').open() as handle:
                fields = {(r['endpoint'], r['field']): r for r in csv.DictReader(handle)}
            self.assertEqual(fields[('/data-vault/{id}/hub-groups', 'hubs[].status')]['exported_as'],
                             'hub_group_members.status')
            self.assertIn(('/data-vaults/release/{id}/objects', 'tab_dv_vs_id'), fields)

    def test_layers_option_drops_fmc_rows_but_keeps_manifest_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data, hubs = fixture()
            save_snapshot(root / 'snapshot', data, hubs)
            args = ['--dv-id', '1', '--release-number', '7', '--snapshot-dir', str(root / 'snapshot'),
                    '--layers', 'rdv,BDV', '--out', str(root / 'out')]
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(inv.main(args), 0)
                self.assertEqual(inv.main(args[:-4] + ['--layers', 'STG', '--out', str(root / 'bad')]), 1)
            with (root / 'out/expected_objects.csv').open() as handle:
                layers = {r['layer'] for r in csv.DictReader(handle)}
            self.assertEqual(layers, {'RDV', 'BDV'})
            manifest = json.loads((root / 'out/manifest.json').read_text())
            self.assertEqual((manifest['expected_objects'], manifest['expected_objects_written']), (12, 7))
            self.assertEqual(manifest['layers_written'], ['RDV', 'BDV'])

    def test_batch_writes_one_folder_per_target_and_combined_csvs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data, hubs = fixture()
            save_snapshot(root / 'snapshot', data, hubs)
            args = argparse.Namespace(project='Project A', target=['Vault A:latest:DEV_DB'], database=None,
                                      bdv_database=None, rdv_schema=None, bdv_schema=None, snapshot_dir=None,
                                      no_derived_objects=False, no_source_lineage=False, release_history=False,
                                      layers=None)
            batch = inv.run_batch(args, root / 'out', lambda raw: inv.SnapshotAPI(root / 'snapshot'))
            self.assertEqual([t['folder'] for t in batch['targets']], ['Vault_A_R7'])
            self.assertTrue((root / 'out/Vault_A_R7/expected_objects.csv').exists())
            with (root / 'out/combined/expected_objects.csv').open() as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 12)
            self.assertEqual({(r['data_vault_name'], r['dv_release_number'], r['database_name']) for r in rows
                              if r['layer'] == 'RDV'}, {('Vault A', '7', 'DEV_DB')})
            self.assertFalse((root / 'out/combined/field_dictionary.csv').exists())
            args.target = ['Vault A:7', 'Vault A:latest']  # the same release twice
            with self.assertRaises(inv.InventoryError):
                inv.run_batch(args, root / 'twice', lambda raw: inv.SnapshotAPI(root / 'snapshot'))
            self.assertFalse((root / 'twice').exists())

    def test_cli_failed_mapping_does_not_publish_partial_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data, hubs = fixture()
            save_snapshot(root / 'snapshot', data, [])
            args = ['--dv-id', '1', '--dv-vs-id', '10', '--database', 'DB',
                    '--snapshot-dir', str(root / 'snapshot'), '--out', str(root / 'out')]
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(inv.main(args), 1)
            self.assertFalse((root / 'out').exists())

    def test_multiple_bv_versions_require_explicit_selection(self):
        data, hubs = fixture()
        class API:
            def get(self, path, paginated=True):
                return [data['release']] if path.endswith('/1/releases') else [data['bv_release']] * 2
        args = argparse.Namespace(dv_id=1, dv_vs_id=10, release_number=None, bv_vs_id=None)
        with self.assertRaises(inv.InventoryError):
            inv.collect(API(), args)


class SelectionTests(unittest.TestCase):
    def test_name_based_cli_and_snapshot_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data, hubs = fixture()
            save_snapshot(root / 'snapshot', data, hubs)
            common = ['--project', 'Project A', '--data-vault', 'Vault A',
                      '--database', 'DB', '--snapshot-dir', str(root / 'snapshot')]
            for i, selector in enumerate([['--release-name', 'Release Seven'],
                                           ['--release-number', '7', '--bv-release-name', 'init']]):
                output = root / str(i)
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(inv.main(common + selector + ['--out', str(output)]), 0)
                manifest = json.loads((output / 'manifest.json').read_text())
                self.assertEqual(manifest['data_vault']['dv_id'], 1)
                self.assertEqual(manifest['project']['project_name'], 'Project A')
            self.assertEqual((root / '0' / 'expected_objects.csv').read_bytes(),
                             (root / '1' / 'expected_objects.csv').read_bytes())

    def test_cli_metadata_export_without_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data, hubs = fixture()
            save_snapshot(root / 'snapshot', data, hubs)
            args = ['--project', 'Project A', '--data-vault', 'Vault A',
                    '--release-number', '7', '--snapshot-dir', str(root / 'snapshot'),
                    '--out', str(root / 'output')]
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(inv.main(args), 0)
            with (root / 'output/expected_objects.csv').open() as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 12)  # includes 5 FMC tables
            self.assertTrue(all(r['database_name'] == '' for r in rows))
            manifest = json.loads((root / 'output/manifest.json').read_text())
            self.assertIsNone(manifest['database'])
            self.assertFalse(list((root / 'output').glob('*.sql')))
            self.assertFalse((root / 'output/reconciliation.csv').exists())

    def test_missing_or_duplicate_names_fail_with_choices(self):
        for rows, name in [([{'name': 'Available'}], 'Typo'),
                           ([{'name': 'Same'}, {'name': 'Same'}], 'Same')]:
            with self.assertRaisesRegex(inv.InventoryError, 'Available values:'):
                inv.select_record(rows, 'name', name, 'Selection')

    def test_bv_name_scoped_to_selected_dv_release(self):
        data, _ = fixture()
        selected = dict(data['bv_release'], bv_vs_id=31, bv_vs_name='Reviewed')
        other = dict(selected, bv_vs_id=99, dv_vs_id=99)
        class API:
            def get(self, path, paginated=True):
                if path == '/data-vault/1/releases':
                    return [data['release']]
                if path == '/data-vaults/1/business-vaults/releases':
                    return [data['bv_release'], selected, other]
                return []
        args = argparse.Namespace(dv_id=1, dv_vs_id=None, release_number=None,
                                  release_name='Release Seven', bv_vs_id=None,
                                  bv_release_name='Reviewed')
        self.assertEqual(inv.collect(API(), args)['bv_release']['bv_vs_id'], 31)
        args.bv_release_name = None
        with self.assertRaisesRegex(inv.InventoryError, '--bv-release-name.*Reviewed'):
            inv.collect(API(), args)


class AuthenticationTests(unittest.TestCase):
    def test_login_posts_json_and_returns_token(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"access_token":"session-token"}'
        opener = MagicMock()
        opener.open.return_value = response
        with patch.object(inv, 'build_opener', return_value=opener) as factory:
            self.assertEqual(inv.login('https://example.invalid/api', 'api-user', 'secret'), 'session-token')
        self.assertIsInstance(factory.call_args.args[0], inv.NoRedirect)
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, 'https://example.invalid/api/login')
        self.assertEqual(request.get_method(), 'POST')
        self.assertEqual(json.loads(request.data), {'username': 'api-user', 'password': 'secret'})
        # urllib's default User-Agent is blocked by Cloudflare on some hosts.
        self.assertEqual(request.get_header('User-agent'), inv.USER_AGENT)

    def test_login_http_failure_redacts_details(self):
        opener = MagicMock()
        opener.open.side_effect = HTTPError('https://example.invalid', 401, 'secret', {}, None)
        with patch.object(inv, 'build_opener', return_value=opener):
            with self.assertRaises(inv.InventoryError) as error:
                inv.login('https://example.invalid', 'api-user', 'secret')
        self.assertIn('HTTP 401', str(error.exception))
        self.assertNotIn('secret', str(error.exception))

    def test_login_rejects_missing_token(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"message":"secret"}'
        opener = MagicMock()
        opener.open.return_value = response
        with patch.object(inv, 'build_opener', return_value=opener):
            with self.assertRaisesRegex(inv.InventoryError, 'missing a valid access_token'):
                inv.login('https://example.invalid', 'api-user', 'secret')

    def test_credential_precedence_and_token_backup(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(inv.os.environ, {}, clear=True):
            folder = Path(temp)
            args = argparse.Namespace(env_file=folder / '.env', token_file=folder / 'token', base_url=None)
            args.env_file.write_text('VAULTSPEED_BASE_URL=https://example.invalid/api\nVAULTSPEED_USERNAME=user\nVAULTSPEED_PASSWORD=secret\n')
            args.token_file.write_text('Bearer backup-token')
            with patch.object(inv, 'login', return_value='login-token') as login:
                self.assertEqual(inv.credentials(args)[1], 'login-token')
                login.assert_called_once_with('https://example.invalid/api', 'user', 'secret')
            with patch.object(inv, 'login', side_effect=inv.InventoryError('Login failed')):
                with self.assertRaisesRegex(inv.InventoryError, 'Login failed'):
                    inv.credentials(args)
            args.env_file.write_text('VAULTSPEED_BASE_URL=https://example.invalid/api\nVAULTSPEED_USERNAME=user\n')
            with self.assertRaisesRegex(inv.InventoryError, 'Set both'):
                inv.credentials(args)
            args.env_file.write_text('VAULTSPEED_BASE_URL=https://example.invalid/api\n')
            self.assertEqual(inv.credentials(args)[1], 'backup-token')
            with patch.dict(inv.os.environ, {'VAULTSPEED_ACCESS_TOKEN': 'env-token'}):
                self.assertEqual(inv.credentials(args)[1], 'env-token')


if __name__ == '__main__':
    unittest.main()
