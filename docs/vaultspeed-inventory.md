# Expected Snowflake objects from VaultSpeed

[`vaultspeed_inventory.py`](../vaultspeed_inventory.py) exports the RDV and BDV objects a selected release is expected to create once its DDL/ETL has run, as CSV files. It uses the VaultSpeed API only; it does not connect to Snowflake, and Excel is not required. Python 3.11+ is required, with no additional packages.

As an alternative to the command line, the interactive menu (`python main.py`) has a **Build Snowflake inventory** option that runs the same inventory.

The intended workflow is to compare modeled objects with Snowflake, identify environment mismatches and unexplained objects, and reduce manual investigation before cleanup. This script supplies only the VaultSpeed side: the modeled list. Comparing it with deployed objects is a separate step, using your own Snowflake listing.

## Export the modeled inventory

Configure `VAULTSPEED_BASE_URL`, `VAULTSPEED_USERNAME`, and `VAULTSPEED_PASSWORD` in `.env` or the environment. Use an API user provisioned for the tenant, or your own credentials if API login is supported. The script exchanges credentials through `POST /login`, keeps the returned access token in memory, and reads metadata using GET requests. Login credentials and responses are not saved to the snapshot.

For tenants where username/password API login does not work, clear both username/password settings and use a bearer token as a backup. Sign in through the browser, open **F12 → Network**, refresh or trigger an API request, and copy its request `Authorization` header token. Save the raw token (or `Bearer ...`) in `token` in the repository root, beside `.env`, or set `VAULTSPEED_ACCESS_TOKEN`. Browser tokens expire and require manual replacement, making this a workaround rather than an ideal automation method.

Environment variables override matching `.env` values. Username/password take priority; supplying only one is an error, and failed login does not silently switch to a token. With both blank, `VAULTSPEED_ACCESS_TOKEN` takes priority over the token file. Offline snapshot replay needs no authentication.

From the repository root:

```bash
python vaultspeed_inventory.py \
  --project "MY_PROJECT" \
  --data-vault "MY_DATAVAULT" \
  --release-number 42 \
  --out exports/inventory-42
```

`--database` is optional and is not used for any API request. It only adds a
caller-supplied deployment database label to output names. With this release's
schema-only parameter settings, the database prefix is determined when DDL/ETL
runs during deployment; the VaultSpeed model does not establish it.

Without `--database`, exported database fields are blank. To label the export for
a specific deployment, add `--database MY_DATAVAULT_DB`; preserve identifier
case by passing its exact spelling without SQL quotes. `--bdv-database` optionally
labels a separate BV database and otherwise defaults to `--database`.
The API cannot verify where a release was deployed. This script does not infer a
database from schema parameter strings.

Supply the project and Data Vault names visible in VaultSpeed. Names match exactly,
including case; the vault is resolved only within the selected project. Choose
`--release-number 42` or `--release-name "Release 42"`. No backend IDs are needed.
If a name is missing or ambiguous, the script stops and reports available values.

The script selects the Business Vault release associated with the selected DV
release automatically when there is exactly one. If multiple exist, it lists their
names; supply `--bv-release-name "init"` to select explicitly. It never silently
chooses the newest release. Advanced ID alternatives remain available through
`--dv-id`, `--dv-vs-id`, and `--bv-vs-id` for older snapshots and troubleshooting.
Do not combine `--dv-id` with project/vault names.

`--release-number latest` selects the Data Vault's highest release number.

### Several Data Vaults or releases in one run

`--target` runs one inventory per Data Vault and release in the project, for
example one per environment:

```bash
python vaultspeed_inventory.py --project EDW --release-history --layers RDV,BDV \
  --target EDW_DATAVAULT_DEV:latest:EDW_DATAVAULT_DEV \
  --target EDW_DATAVAULT_UAT:122:EDW_DATAVAULT_UAT \
  --target EDW_DATAVAULT_PROD:54:EDW_DATAVAULT_PROD \
  --out exports/all-environments
```

Each target is `DATA_VAULT[:RELEASE[:DATABASE]]`; the release defaults to `latest`
and the database label to `--database`. The output folder holds one complete
inventory per target (`<data vault>_R<release>/`, each with its own manifest and
`raw/` snapshot), `combined/` with each CSV stacked across targets, and
`batch_manifest.json`. Every row starts with the Data Vault and release columns,
so the combined files can be loaded into one table. Nothing is published unless
every target succeeds. Each target's BV release must be unambiguous.

Live snapshots include the project/vault lookup responses, so the same name-based
command works for offline replay. Older snapshots without these responses require
`--dv-id` (the recorded ID is in `manifest.json` or `expected_objects.csv`).
The manifest records the selected project, vault, DV release, and BV release.

The default schema names come from the release parameters `SCHEMA_FL` and `SCHEMA_BV`. Override them using `--rdv-schema` / `--bdv-schema` when the target environment differs. Use `--bdv-database` if RDV and BDV reside in different databases. Schema and table names are used as returned by the API. Business-view names are uppercased, because the generated ETL creates them as quoted uppercase identifiers (for example business name `view_LAS_EVENT_CUSTOMER` becomes `"BDV"."VIEW_LAS_EVENT_CUSTOMER"`).

An output directory must be new. Failed API calls, ignored/repeating pagination, inconsistent identities, unresolved current (`E`/`N`) grouping members, ambiguous releases, and conflicting physical names stop the run before any inventory is published. Each live run collects a fresh snapshot rather than reusing previous requests.

## Output files

Every CSV except `field_dictionary.csv` starts with the same seven columns, so files
from several runs can be stacked: `data_vault_name`, `dv_id`, `dv_release_number`,
`dv_vs_id`, `bv_release_name`, `bv_release_number`, `bv_vs_id`.

| File | Contents |
| --- | --- |
| `expected_objects.csv` | One row per schema/object (with optional database label), with expected Snowflake type, VaultSpeed type, layer, object IDs, underlying object for views, the BDV views on each base table (`bdv_view_names`, blank when there is none), the evidence basis, and the source objects feeding it (see [Source lineage](#source-lineage)). This is the main output: the expected RDV/BDV object list. |
| `object_sources.csv` | One row per expected object and contributing source object: the object's `tab_dv_vs_id` / `tab_dv_business_view_id`, source name and release, source-level definition, modeled (split) object, physical source table, incremental/init/staging qualified names, and the matching rule. |
| `hub_group_members.csv` | Original source hub → effective grouped hub mapping, source release and member IDs, status, and resolution. `tab_dv_vs_id` is the grouped hub's, for joining to `expected_objects`. Includes `D` records without promoting them to physical expectations. |
| `object_relationships.csv` | Parent → dependent pairs: base table → business view (`business_view_of`), hub → link (`link_references_hub`, from API adjacency IDs), hub or link → satellite (`satellite_of`, with source lineage only), LAS satellite → its temp table (`load_temp_table_of`). Both ends carry `tab_dv_vs_id` and `tab_dv_business_view_id`. |
| `review_objects.csv` | Objects that are in the release metadata but not expected (see [Review categories](#review-categories)), disabled business views, unmatched source definitions, and `unverified_configuration` settings. |
| `source_overview_names.csv` | Source-oriented overview names absent from the physical object catalog. Informational records; these names are not added as physical expectations. |
| `object_history.csv` | With `--release-history` only: every RDV/BDV object name defined by any release of the Data Vault, with first and last release seen and its status against the selected release (see [Release history](#release-history)). |
| `delta_generations.csv` | Every delta generation (`deploy_type = COMP` in `/generations`) of the Data Vaults in the selected Data Vault's project, with `backup_suffix` (`_V<generation_id>`), the Data Vault it ran for, its time and `generation_info`. A delta that restructures a table renames the old table to `<name>_V<generation_id>` and does not drop it, so this file confirms `_V` backup tables (category E), including backups of tables VaultSpeed has since removed. Other Data Vaults of the project are included because a database can hold backups made by a Data Vault it no longer uses. Omitted when replaying a snapshot taken before this file existed. |
| `field_dictionary.csv` | Every field each API endpoint returned during the run (not only exported ones), with JSON types, how many records had a value, a sample value, and the CSV column it feeds (`exported_as`, blank if none). Nested lists appear as `parent[].field`. |
| `manifest.json` | Release identity, schemas, counts, scope limitations, API evidence, and export checksums. |
| `raw/` | Checksummed API responses and `snapshot.json` for live runs. Allows offline reproduction. |

`--layers RDV,BDV` leaves FMC rows out of the CSVs (any of `RDV`, `BDV`, `FMC`);
relationship rows are kept only when both ends are kept. The counts in
`manifest.json` still describe the whole release, and `expected_objects_written`
gives the rows written.

The inventory identifies each object by **`schema_name`, `object_name`**, with an optional caller-supplied `database_name`. `object_type` distinguishes expected tables and views. The IDs belong to different domains and are not interchangeable:

| ID | Identifies |
| --- | --- |
| `dv_id` / `dv_vs_id` | A Data Vault / one release of it. |
| `bv_vs_id` | One Business Vault release. |
| `src_id` / `src_vs_id` | A source / one release of it. |
| `tab_dv_id` | A hub or link across releases; it stays the same when the object is renamed. The API returns it only for hubs and links, so it is blank for other types. |
| `tab_dv_vs_id` | An object in one DV release; new in every release. A view row carries its base table's value, and an LAS temp table its satellite's. |
| `tab_dv_business_view_id` | A business view in one BV release. |
| `tab_src_dv_id` / `tab_src_dv_vs_id` | A source-level definition (before grouping) / one release of it. |

To join to `expected_objects`, use `tab_dv_vs_id` together with
`tab_dv_business_view_id` (blank for tables), or schema and object name.

### Review categories

| `category` | Meaning |
| --- | --- |
| `retired_in_place` | A hub or link with status `D` in the release: it lost its last source, VaultSpeed keeps it in the model but generates nothing for it. It still exists in Snowflake with its history. Satellites have no status in the API; see [Release history](#release-history). |
| `release_object_not_generated` | In the release object catalog but absent from the DV overview and not the target of a business view, so the release does not generate it. Typically retired in place; only some retired objects stay in the catalog. |
| `overview_status` | The DV overview lists the object with a status other than current (blank, `E` or `N`). |
| `blocked_object_with_generated_view` / `business_view_on_blocked_object` | An object with a non-current overview status whose business view still has `generate = true`. Neither is listed as expected. |
| `disabled_business_view` | A business view with `generate = false`. |
| `satellite_parent_ambiguous` | The satellite's source definitions point at more than one DV parent, so no `satellite_of` row is written. |
| `unresolved_source_definition`, `source_object_not_found`, `no_source_lineage` | Source lineage gaps (see below). |
| `unverified_configuration` | A setting the derived-object rules were not checked with. |

## What is expected to exist

The inventory covers standard SQL Snowflake core objects:

1. **RDV base tables:** current definitions corroborated by an exact name in the DV overview or a current BV mapping to the catalog's physical object name. This retains base tables even if their BV alias has `generate = false`, and retains current tables that have no BV alias.
2. **BDV cross-source base tables:** the catalog's `LNA` / `LAS` definitions, classified using `/metadata/object-types`, with a current BV mapping. These belong in the BV schema. Their names must not be added to the RDV schema merely because they appear in the object-version catalog.
3. **BDV views:** business view definitions with `generate = true`, using `business_name` for the physical view name and the catalog target for the underlying object.

These three groups have `basis_type = api_metadata`. Two further groups are generated by VaultSpeed but not listed by any object endpoint; the script derives them from project and system parameters (`basis_type = parameter_rule`):

4. **BDV temp tables for links-across-sources satellites:** `TEMP_TABLE_PREFIX` + `_` + each `LAS` satellite's name, in `SCHEMA_BV` (object type `LAS_TEMP`).
5. **FMC load-control tables** (when `USE_FMC = Y`): in `SCHEMA_FMC`, named by `LOAD_CYCLE_INFO_TABLE_NAME`, `DV_` + that name, `FMC_BV_LOADING_WINDOW_TABLE_NAME`, `FMC_LOADING_HIST_TABLE_NAME`, and `FMC_OBJECT_LOADING_HIST_TABLE_NAME` (object types `BVLCI`, `DVLCI`, `BVLWT`, `FMCH`, `FMCOH`).

The rules for groups 4 and 5 come from the generated DDL, not from an API contract. Caveats:

- They were checked against the generated code of a real release (VaultSpeed 8.0.3.2; see the check below) with `USE_FMC = Y`, `FMC_TYPE = Airflow`, and `STORE_TEMP_IN_STAGING = Y`. With other values the script still runs but lists the setting in `review_objects.csv` (`unverified_configuration`). For example, with `STORE_TEMP_IN_STAGING = N` VaultSpeed puts the other temp tables in the vault schemas, and those are not listed.
- `DV_LOAD_CYCLE_INFO` has no naming parameter of its own; its name is `DV_` + `LOAD_CYCLE_INFO_TABLE_NAME`, as observed in the DDL.
- `FMC_LOADING_WINDOW_TABLE_NAME` (`FMC_LW_TBL`) is set as a parameter, but VaultSpeed did not create that table, so it is not listed.
- The `TMP_SLAS_` tables are in the BV schema even though `STORE_TEMP_IN_STAGING = Y` moves all other temp tables to staging.
- A new VaultSpeed version can change these rules; re-check against its DDL.

Use `--no-derived-objects` to list only `api_metadata` rows, or to replay a snapshot taken before these rows were added.

**Check against generated code.** For a real release, the DDL creates the tables in the `RDV`, `BDV`, and `FMC` schemas, and the ETL creates the business views in `BDV`. Both were generated with VaultSpeed 8.0.3.2 and downloaded with `GET /generations/business-vault/release/{bv_vs_id}/download/name/{file_name}`. The export matched them exactly, with no differences in schema, name, or type. The review definitions appear in neither package, and neither contains PITs or bridges. Outside these schemas, the ETL also creates load procedures in a procedure schema and delta-firewall views in the source `*_DFV` schemas; both are out of scope.

Grouping-member records include current members resolved by ID and `D` records retained as context. VaultSpeed's status codes, on overview rows, hub-group members, hubs and links, are `E` existing, `N` new in this release (for example in the production release that first deployed a source), and `D` deleted from the source but kept in the model; the overview leaves the status blank for existing objects. `E` and `N` are treated alike. The remaining object-version catalog definitions are review records. Their presence in an API response is insufficient to classify them as current physical objects.

Some source-oriented overview names differ from the generated names. For example, the overview contains `SH_CLIENT_CUSTOMER_CUSTOMER_SOURCE_A`, while the catalog and BV mapping identify `SH_CUSTOMER_SOURCE_A`. The script uses explicit BV target mappings to establish the latter's physical name; the expected inventory never infers modeled object names from prefixes or short names. (The parameter-derived temp tables apply `TEMP_TABLE_PREFIX` to names already established from the catalog.) (Source lineage uses constrained name rules only to attach sources to objects already established here; see below.)

For example, for a grouped hub:

```text
Original source hub: SOURCE_A / H_CLIENT_CUSTOMER
    membership → grouped hub H_CUSTOMER
Expected table: MY_DATAVAULT_DB.RDV.H_CUSTOMER
Expected view:  MY_DATAVAULT_DB.BDV.H_CLIENT_CUSTOMER
```

The logical source hub is not an additional expected RDV table. An observed older `RDV.H_CLIENT_CUSTOMER` requires migration/dependency review.

## Source lineage

An object can be fed by several sources and source objects: a grouped hub by every
member hub's source object, a grouped link by every member link's. The source
columns therefore hold semicolon-separated lists:

| Column | Contents |
| --- | --- |
| `source_count` | Distinct (source, modeled source object) pairs feeding the object. |
| `incr_source_objects` | `SCHEMA_CDC.<physical source table>`: what incremental (INCR) code reads. |
| `init_source_objects` | `SCHEMA_INI.<physical source table>`: what initial-load (INIT) code reads. |
| `stg_objects` | `SCHEMA_STG.<modeled source object>`: the VaultSpeed staging table. |
| `source_resolution` | Rule(s) that matched the source definitions to this object, joined with `+`. |

Schemas come from each source's parameters (`/parameters/{dv_vs_id}/source`). INIT
and INCR schemas are sometimes the same value, and may include a database prefix.
Split objects stage under their modeled name but read the original physical table,
so two splits can share one `incr_source_objects` entry while listing two `stg_objects`.
For example, a grouped hub `RDV.H_CUSTOMER` can list several source objects across
SOURCE_A, SOURCE_B, and SOURCE_C; the view `BDV.H_CLIENT_CUSTOMER`
shows the same list.

The API has no single DV-object-to-source endpoint, so the script reads each source
release's definitions (`/source/release/{src_vs_id}/hubs/{tab_type_id}` for hubs,
links, satellites, and references, each naming its source object) and matches them
to release objects. Each rule is ID-based or requires exactly one candidate:

| Rule | Meaning |
| --- | --- |
| `overview_id` | The DV overview row carries the definition's ID and the generated name. |
| `hub_group_member` | Explicit hub-group membership (`E` or `N` status), resolved by ID. |
| `overview_id_name_tokens` | Overview ID whose source-oriented name reorders the generated name's tokens; unique within object type and source release. |
| `link_member_hub_set` | A grouped link member: same link type and set of DV hubs as a resolved link in its source release (`_cross_source` when the group spans releases). Hubs come from `/source/sdvv/relationships/{id}`. |
| `satellite_parent` | A satellite on a grouped parent: the only unassigned DV satellite of that type and source release named after the DV parent. |
| `source_name` | Source-level name equals the release object's name and type. |
| `inferred_cross_source_*` | Links across sources have no source-level definition in the API. Their sources are inferred from the adjacent hubs' sources within the link's own source release; their satellites take the parent link's sources. |

The name-based rules (`overview_id_name_tokens`, `satellite_parent` and the
`inferred_cross_source_*` satellite rule) take each object type's table prefix from the
project parameters `<TYPE>_TABLE_PREFIX` (for example `SAT_TABLE_PREFIX = SH`,
`LNA_TABLE_PREFIX = LAS`), so customer naming conventions, multi-token prefixes and
blank prefixes are handled. A type whose prefix parameter is missing is not matched by
name. Object type codes such as `LNK`, `LND` and `SAT` in the script are VaultSpeed's
fixed type identifiers, not table prefixes.

Unmatched definitions are listed in `review_objects.csv` (`unresolved_source_definition`)
rather than guessed; base objects without sources are listed as `no_source_lineage`.

`satellite_of` rows in `object_relationships.csv` come from the same source-level
definitions: each satellite definition references its parent hub or link definition
(`/source/sdvv/relationships/{id}`), and both resolve to DV objects. A satellite on
a link across sources takes the link matched by the parent-link name rule. This
gives an orphan check that does not depend on Snowflake foreign keys.
`manifest.json` counts the rows (`satellite_of`) and the expected satellites without
one (`satellites_without_parent`).

For a real release, every source-level definition resolved and every expected
object had sources. Compared with a metadata export of the same release, all
three columns matched exactly for every RDV table. For the `SLAS_` satellites
the INCR/INIT sources matched, but `stg_objects` listed every `EVENT` split where
the export showed one each. The `LAS_` links had no source rows in the export
to compare against. Treat `inferred_cross_source_*` rows accordingly.

## Release history

`--release-history` reads the object catalog of every release of the Data Vault
(`/data-vaults/release/{dv_vs_id}/objects`) and the business views of every BV
release (`/business-vault/{bv_vs_id}/business-views`, `generate = true` only), and
writes one row per schema, object name and object type to `object_history.csv`.
It adds one request per DV release and one per BV release, plus the hub and link
id endpoints (`/data-vault/{dv_vs_id}/hubs`, `/naming/lnks`, `/naming/lnds`,
`/naming/nhls`) for each release in which a missing hub or link was last seen. For
a Data Vault with 177 releases and 150 BV releases this took about five minutes.

The statuses map to the cleanup categories (A expected, B retired in place, C
removed earlier, D old name):

| `history_status` | Category | Meaning | `related_object` |
| --- | --- | --- | --- |
| `expected` | A | In `expected_objects.csv` for the selected release. | |
| `retired_in_place` | B | A hub or link with status `D` in the selected release: it lost its last source and VaultSpeed keeps it in the model without generating it. | |
| `retired_in_place_inferred` | B | A satellite named after a retired hub or link: the satellite prefix (`SAT_`, `LKS_` or `LDS_TABLE_PREFIX`) followed by the parent's name without its own prefix, with no current hub or link matching the name more closely. Inferred from the name. | The retired parent |
| `renamed` | D | A hub or link whose `tab_dv_id`, in the last release that listed it, belongs to a current object under another name. | The current name |
| `merged_into_group` | D | A hub table under a source hub's original name, now loaded into a hub group. | The group hub |
| `renamed_inferred` | D | A satellite named after the old name of a renamed hub or link, where the current release has a satellite with the same name after the new parent name (for example `SL_CLIENT_AGREEMENT_CLIENT_CLIENT_AGREEMENT_SALESFORCE_CLIENT`, now `SL_CLIENT_AGREEMENT_CLIENT_SALESFORCE_CLIENT`). Inferred from the names; no current hub or link may match the old name more closely. | The current satellite |
| `in_release_not_expected` | B or review | In the selected release's catalog but not an expected object, and not explained by the statuses above. | |
| `absent_seen_in_earlier_release` | C (or B) | Not in the selected release; defined by an earlier one. Removed from the model, or a satellite retired on its own. | |
| `absent_seen_in_later_release_only` | | First defined after the selected release, for example not yet promoted. | |

`tab_dv_id` is VaultSpeed's id for an object across releases; it survives renames.
The API returns it only for hubs (`/hubs`, `/hub-groups`) and links (`/naming/*`),
together with each one's status (`E` or `N` current, `D` retired in place). Satellites,
references and links across sources have neither, so a satellite is only matched
to a retired or renamed parent by its name. A satellite retired on its own, or one
whose name does not follow its parent's, appears as `absent_seen_in_earlier_release`. The release object catalog leaves out most
retired objects, so they are found through the id endpoints and through the
earlier releases that still listed them.

For DEV release 164 of a real Data Vault (177 releases), the history listed 15
retired hubs and links, 16 satellites inferred retired with them, 1 more catalog
satellite not generated, 9 renames (for example `H_VISION_CARE_SALES_CONTACT`,
now `H_CONTACT`), 15 satellites of renamed hubs and links, 4 source hubs merged
into groups (`H_CLIENT_CONTACT` into `H_CONTACT`), and 386 other names from earlier
releases. The 32 retired objects
compare with 35 found by querying VaultSpeed's repository directly.

Release numbers are returned as text and are ordered numerically (`99` before
`108.1` before `164`). The physical schema of each row is the selected release's
`SCHEMA_FL` / `SCHEMA_BV`, not the schema an earlier release used.

## Using the export

Use `expected_objects.csv` as the modeled inventory for your own Snowflake
analysis. The script exports VaultSpeed metadata only; it does not generate SQL,
connect to Snowflake, or compare warehouse objects. Deployment and actual object
existence must be established separately.

## Scope and interpretation

This implementation covers core RDV/BDV objects, the BV temp tables for links-across-sources satellites, and FMC load-control tables. STG/EXT/INI/MTD objects (including temp tables placed in staging schemas), other runtime helpers, PITs, bridges, Studio/custom outputs, procedures, sequences, and tasks are outside its inventory. Objects from those families may exist legitimately in the queried schemas. Custom DDL that changes a core object's physical type is also outside the model assumptions. The manifest records these limitations explicitly.

`/data-vaults/release/{id}/objects` returns business-vault definitions as well as RDV objects, so the script classifies each entry using the API's layer metadata rather than treating every entry as RDV.

The script does not assert that the selected release was deployed, parse migration/DDL/ETL artifacts (the DDL comparison above was a one-off check), prove data movement, or establish safe object deletion. Choose the release appropriate to the environment being inspected and review that deployment context before interpreting differences.

Grouping membership and business-view mappings are explicit API relationships. `object_relationships.csv` additionally supplies verified hub/link adjacency, including links across sources. Source lineage is object-level; full column transformations remain a separate extension.

## Reproduce and test

Offline replay requires no credentials or network access. Snapshots are verified by checksum and are never silently mixed with live data. Keep the snapshot directory when sharing a reproducible result; it contains VaultSpeed project metadata but does not contain the bearer token.

From the repository root:

```bash
python -m unittest discover -s tests -q
```

Tests cover grouping IDs/statuses, layer classification, source/generated naming differences, disabled views, tables without aliases, historical definitions, collisions, optional database labels, pagination, snapshot integrity, failure before publishing partial results, parameter-derived temp and FMC tables (including disabled FMC and unverified settings), each source-lineage rule (including ambiguous candidates left unresolved), table prefixes from parameters, satellite parents, the release context columns and join ids, `--layers`, batch mode, the field dictionary, delta generations, and every release-history status.
