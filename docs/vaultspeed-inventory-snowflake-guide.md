# Run the VaultSpeed inventory in Snowflake

This guide shows how to run the supplied `vaultspeed_inventory.py` inside Snowflake without installing Python on a workstation. An administrator configures network access and credentials once. Users then run a SQL `CALL` from Snowsight.

The procedure imports the supplied Python file and reuses its API collection and transformation functions. A small inline handler replaces the command-line entry point. Results are saved in a Snowflake table, and the raw API snapshot is saved as a zip file in an internal stage, instead of a local CSV directory.

**Deployment status:** this is a deployment example, not an installed procedure. The handler's Python logic has been run outside Snowflake against a VaultSpeed tenant with stand-ins for the Snowflake session and Secret API. The SQL, the Snowflake runtime behaviour (external access, Secret retrieval, stage upload, thread use), and the procedure as a whole have not been executed in a Snowflake account. Validate it in a development environment before operational use.

## 1. Confirm prerequisites

You will need:

- The supplied `vaultspeed_inventory.py` file.
- A Snowflake warehouse and access to Snowsight.
- An administrator able to create a network rule, Secret, and external access integration, and grant access to them.
- A deployment role able to create tables, stages, and Python procedures in a dedicated schema.
- The VaultSpeed HTTPS API base URL and API-enabled username/password.
- The exact project name, Data Vault name, and DV release number. If multiple BV releases belong to the DV release, also obtain the BV release name.

First confirm that Snowflake can reach the VaultSpeed API hostname. A workstation VPN connection does not give Snowflake that same connectivity. A private endpoint requires an appropriate private connectivity design before using this example.

The supplied script uses Python's standard library. The procedure below uses Python 3.12 and adds Snowpark for writing the results to Snowflake.

## 2. Create the deployment objects

The examples use `TOOLS_DB.VAULTSPEED_QA`. Replace this with your approved database and schema **throughout the SQL and inline Python**, and select your deployment role and warehouse before running the statements. The database is assumed to exist.

```sql
CREATE SCHEMA IF NOT EXISTS TOOLS_DB.VAULTSPEED_QA;

-- Holds vaultspeed_inventory.py.
CREATE STAGE IF NOT EXISTS TOOLS_DB.VAULTSPEED_QA.INVENTORY_CODE
    DIRECTORY = (ENABLE = TRUE);

-- Holds one raw API snapshot zip per run (VaultSpeed project metadata).
CREATE STAGE IF NOT EXISTS TOOLS_DB.VAULTSPEED_QA.INVENTORY_SNAPSHOTS
    DIRECTORY = (ENABLE = TRUE);

CREATE TABLE IF NOT EXISTS TOOLS_DB.VAULTSPEED_QA.INVENTORY_RUNS (
    RUN_ID VARCHAR,
    COLLECTED_AT TIMESTAMP_TZ,
    DOCUMENT VARIANT
);
```

Each successful call inserts one row. Its document holds the selected release, the expected objects, review records, relationships, hub-group membership, source lineage (when requested), and API request evidence. Earlier runs remain available.

## 3. Configure VaultSpeed access

Have the administrator run the following using your actual credentials. The example uses the VaultSpeed API endpoint `https://app.vaultspeed.com/api`; replace it if your tenant uses another host. The egress rule allows Snowflake to connect to that API host on port 443. The network rule takes a hostname and port, without `https://` or a URL path.

```sql
CREATE NETWORK RULE TOOLS_DB.VAULTSPEED_QA.VAULTSPEED_API_RULE
    MODE = EGRESS
    TYPE = HOST_PORT
    VALUE_LIST = ('app.vaultspeed.com:443');

CREATE SECRET TOOLS_DB.VAULTSPEED_QA.VAULTSPEED_CREDENTIALS
    TYPE = PASSWORD
    USERNAME = '<VaultSpeed API username>'
    PASSWORD = '<VaultSpeed API password>';

CREATE EXTERNAL ACCESS INTEGRATION VAULTSPEED_API_ACCESS
    ALLOWED_NETWORK_RULES = (
        TOOLS_DB.VAULTSPEED_QA.VAULTSPEED_API_RULE
    )
    ALLOWED_AUTHENTICATION_SECRETS = (
        TOOLS_DB.VAULTSPEED_QA.VAULTSPEED_CREDENTIALS
    )
    ENABLED = TRUE;
```

Create the Secret through your organization's approved credential-management process. Do not put actual credentials in shared deployment files. The handler retrieves the Secret at runtime and keeps the VaultSpeed access token in memory; neither is written to the table or the snapshot.

Grant the procedure deployment role access, replacing `VAULTSPEED_DEPLOYER` with the actual role:

```sql
GRANT USAGE ON DATABASE TOOLS_DB TO ROLE VAULTSPEED_DEPLOYER;
GRANT USAGE ON SCHEMA TOOLS_DB.VAULTSPEED_QA
    TO ROLE VAULTSPEED_DEPLOYER;
GRANT READ ON SECRET TOOLS_DB.VAULTSPEED_QA.VAULTSPEED_CREDENTIALS
    TO ROLE VAULTSPEED_DEPLOYER;
GRANT USAGE ON INTEGRATION VAULTSPEED_API_ACCESS
    TO ROLE VAULTSPEED_DEPLOYER;
```

That role also needs the schema creation privileges and object access needed for steps 2 and 5. If another role created the stages or table, grant the deployment role `READ` on `INVENTORY_CODE`, `READ`/`WRITE` on `INVENTORY_SNAPSHOTS`, and `INSERT` on the table. Account-specific role provisioning remains with the administrator.

Snowflake documents the network, Secret, and integration setup in [Creating and using an external access integration](https://docs.snowflake.com/en/developer-guide/external-network-access/creating-using-external-network-access).

## 4. Upload the supplied Python file

Use Snowsight's **Load files into a Stage** flow to upload `vaultspeed_inventory.py` (from the repository root) to `TOOLS_DB.VAULTSPEED_QA.INVENTORY_CODE`, at the root of the stage. Uploading a file through the browser does not require Python on the workstation.

Verify the upload:

```sql
LIST @TOOLS_DB.VAULTSPEED_QA.INVENTORY_CODE;
```

The procedure's `IMPORTS` path must match the uploaded filename and any folder path. See [Staging files using Snowsight](https://docs.snowflake.com/en/user-guide/data-load-local-file-system-stage-ui).

When you receive a new version of the script, upload it over the old file. The procedure picks it up on the next call; re-create the procedure only if this guide's handler changes.

## 5. Create the Python procedure

The handler below uses the configured VaultSpeed API base URL, including its API path prefix if present. Its hostname must match the egress rule in step 3. Do not append `/login`; the supplied script does that itself.

The handler imports the supplied module without calling `main()`. It calls `build_tables()`, the same function the command line uses to produce its CSV files, avoiding command-line parsing, `.env` files, token files, and process-wide environment changes. The run document therefore holds the same tables and columns as the CSV export.

```sql
CREATE OR REPLACE PROCEDURE TOOLS_DB.VAULTSPEED_QA.VAULTSPEED_INVENTORY(
    PROJECT_NAME VARCHAR,
    DATA_VAULT_NAME VARCHAR,
    RELEASE_NUMBER VARCHAR,
    DEPLOYMENT_DATABASE VARCHAR,
    BV_RELEASE_NAME VARCHAR DEFAULT NULL,
    INCLUDE_SOURCE_LINEAGE BOOLEAN DEFAULT TRUE,
    INCLUDE_RELEASE_HISTORY BOOLEAN DEFAULT TRUE,
    LAYERS VARCHAR DEFAULT 'RDV,BDV'
)
RETURNS VARIANT
LANGUAGE PYTHON
RUNTIME_VERSION = '3.12'
PACKAGES = ('snowflake-snowpark-python')
IMPORTS = ('@TOOLS_DB.VAULTSPEED_QA.INVENTORY_CODE/vaultspeed_inventory.py')
HANDLER = 'run'
EXTERNAL_ACCESS_INTEGRATIONS = (VAULTSPEED_API_ACCESS)
SECRETS = (
    'vaultspeed_credentials' =
        TOOLS_DB.VAULTSPEED_QA.VAULTSPEED_CREDENTIALS
)
EXECUTE AS OWNER
AS
$$
import json
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import uuid

import _snowflake
import vaultspeed_inventory as inventory

BASE_URL = 'https://app.vaultspeed.com/api'
RUNS_TABLE = 'TOOLS_DB.VAULTSPEED_QA.INVENTORY_RUNS'
SNAPSHOT_STAGE = '@TOOLS_DB.VAULTSPEED_QA.INVENTORY_SNAPSHOTS'

def run(session, project_name, data_vault_name, release_number,
        deployment_database, bv_release_name, include_source_lineage,
        include_release_history, layers):
    for label, value in (
        ('Project name', project_name),
        ('Data Vault name', data_vault_name),
        ('Release number', release_number),
    ):
        inventory.required_text(value, label)

    # NULL leaves the optional deployment database label blank.
    args = SimpleNamespace(
        project=project_name, data_vault=data_vault_name, dv_id=None,
        release_number=release_number, release_name=None, dv_vs_id=None,
        bv_release_name=bv_release_name, bv_vs_id=None,
        database=deployment_database, bdv_database=None,
        rdv_schema=None, bdv_schema=None,
        no_derived_objects=False,
        no_source_lineage=not include_source_lineage,
        release_history=bool(include_release_history),
        layers=layers,
    )

    run_id = str(uuid.uuid4())
    started_at = inventory.utc_now()
    credential = _snowflake.get_username_password('vaultspeed_credentials')
    token = inventory.login(BASE_URL, credential.username, credential.password)

    with tempfile.TemporaryDirectory(dir='/tmp') as work_dir:
        raw_dir = Path(work_dir) / 'raw'
        api = inventory.LiveAPI(BASE_URL, token, raw_dir, page_size=500, workers=4)
        built = inventory.build_tables(api, args)
        data, result = built['data'], built['result']
        lineage, history = built['lineage'], built['history']

        document = {
            'run_id': run_id,
            'started_at': started_at,
            'finished_at': inventory.utc_now(),
            'api_base_url': BASE_URL,
            'mode': 'live_get_only',
            'project': data['project'],
            'data_vault': data['data_vault'],
            'release': data['release'],
            'bv_release': data['bv_release'],
            'database': deployment_database,
            'bdv_database': deployment_database,
            'deployment_verified': False,
            'complete_for_all_snowflake_objects': False,
            'derived_objects_verified_config': inventory.VERIFIED_CONFIG,
            'context': built['context'],
            'layers_written': list(built['layers']),
            'schemas': result['schemas'],
            'counts': result['counts'],
            'source_lineage': lineage['counts'] if lineage else None,
            'release_history': history['counts'] if history else None,
            # One array of row objects per CSV file, keyed by file name without .csv.
            'tables': {name: rows for name, (fields, rows) in built['tables'].items()},
            # Request evidence without response bodies; the bodies are in the snapshot zip.
            'endpoint_evidence': {
                path: {k: v for k, v in record.items() if k != 'data'}
                for path, record in api.records.items()
            },
            'snapshot_location': f'{SNAPSHOT_STAGE}/{run_id}/raw.zip',
        }
        payload = json.dumps(document)

        # Zip the checksummed responses; unzipped, the raw/ folder replays offline
        # with: python vaultspeed_inventory.py ... --snapshot-dir raw
        archive = shutil.make_archive(str(Path(work_dir) / 'raw'), 'zip', work_dir, 'raw')
        session.file.put(archive, f'{SNAPSHOT_STAGE}/{run_id}',
                         auto_compress=False, overwrite=False)

    # Insert only after every API call, mapping check, and snapshot upload succeeds.
    session.sql(
        f'''INSERT INTO {RUNS_TABLE} (RUN_ID, COLLECTED_AT, DOCUMENT)
            SELECT ?, CURRENT_TIMESTAMP(), PARSE_JSON(?)''',
        params=[run_id, payload],
    ).collect()

    return {
        'run_id': run_id,
        'expected_objects': len(result['objects']),
        'review_objects': len(result['review']),
        'context': built['context'],
        'counts': result['counts'],
        'source_lineage': lineage['counts'] if lineage else None,
        'release_history': history['counts'] if history else None,
        'snapshot_location': document['snapshot_location'],
        'deployment_verified': False,
    }
$$;
```

The handler writes to fixed destinations using the procedure owner's privileges. Callers do not choose a target table or stage, or supply credentials. Grant execution only to the intended operators.

Notes on the handler:

- **Derived objects** (the BV temp tables for links-across-sources satellites and the FMC tables) are always included, as in the command-line default. They need two extra GETs (`/parameters/{release}/project` and `/system`). See "What is expected to exist" in [vaultspeed-inventory.md](vaultspeed-inventory.md#what-is-expected-to-exist) for their caveats.
- **Source lineage** (on by default) adds roughly 1,500 GET requests, four at a time; a release with ~1,700 objects took a few minutes from a workstation. It is also what produces the `satellite_of` relationships. Without it, a run makes about 100 requests.
- **Release history** (on by default) adds one request per DV release and one per BV release, plus a few per release in which a renamed hub or link was last seen. For a Data Vault with 177 releases this took about five minutes.
- **Layers** defaults to `RDV,BDV`, leaving the FMC tables out of the tables; pass `'RDV,BDV,FMC'` to keep them.
- **Size:** for a release with ~1,700 objects, lineage and history, the run document is a few MB of JSON and the snapshot zip several MB. The document must stay within Snowflake's maximum `VARIANT` size for your account; if it does not, turn off release history for that call.
- **Uploading a snapshot:** if `session.file.put` is not permitted in your environment, remove that call and the `snapshot_location` entries; the table row still holds the results and request checksums, but not the response bodies.

`RELEASE_NUMBER` accepts `'latest'` for the Data Vault's highest release number. This example uses the release's `SCHEMA_FL` and `SCHEMA_BV` values and one optional deployment database label for both layers. To expose the script's schema overrides, separate BDV database, release-name selection, or `--no-derived-objects`, extend the procedure parameters and handler deliberately.

The table stores structured results; the stage stores the raw snapshot. The procedure does **not** create the command-line export's CSV files or `manifest.json`. Its run document carries release identity and key scope flags, but is a separate output contract.

See Snowflake's [CREATE PROCEDURE reference](https://docs.snowflake.com/en/sql-reference/sql/create-procedure) for runtime, import, and handler configuration, and the [Secret API reference](https://docs.snowflake.com/en/developer-guide/external-network-access/secret-api-reference) for credential retrieval.

## 6. Grant user access

Replace `VAULTSPEED_OPERATOR` and `QA_WH` with your operator role and warehouse. Granting `SELECT` on the run table also permits reading the VaultSpeed metadata retained in each document; access to the snapshot stage is not needed to run the procedure and can be granted separately.

```sql
GRANT USAGE ON DATABASE TOOLS_DB TO ROLE VAULTSPEED_OPERATOR;
GRANT USAGE ON SCHEMA TOOLS_DB.VAULTSPEED_QA
    TO ROLE VAULTSPEED_OPERATOR;
GRANT USAGE ON WAREHOUSE QA_WH TO ROLE VAULTSPEED_OPERATOR;
GRANT USAGE ON PROCEDURE
    TOOLS_DB.VAULTSPEED_QA.VAULTSPEED_INVENTORY(
        VARCHAR, VARCHAR, VARCHAR, VARCHAR, VARCHAR, BOOLEAN
    ) TO ROLE VAULTSPEED_OPERATOR;
GRANT SELECT ON TABLE TOOLS_DB.VAULTSPEED_QA.INVENTORY_RUNS
    TO ROLE VAULTSPEED_OPERATOR;
```

Operators do not need direct access to the Secret to invoke this owner-rights procedure.

## 7. Run the inventory

From a Snowsight SQL worksheet, select the operator role and warehouse, then run:

```sql
CALL TOOLS_DB.VAULTSPEED_QA.VAULTSPEED_INVENTORY(
    'MY_PROJECT',
    'MY_DATAVAULT',
    '42',
    'MY_DATAVAULT_DB'
);
```

Replace these illustrative values with the selected VaultSpeed project, Data Vault, release number, and deployment database. Names match exactly, including case. The database argument is a caller-supplied output label; it does not select a VaultSpeed release or verify deployment. Pass SQL `NULL` to leave that label blank.

If the script reports multiple associated BV releases, pass the exact BV release name as the fifth argument. The sixth to eighth arguments switch source lineage and release history off, or choose the layers. Call the procedure once per environment, each with its own Data Vault:

```sql
CALL TOOLS_DB.VAULTSPEED_QA.VAULTSPEED_INVENTORY('EDW', 'EDW_DATAVAULT_DEV', 'latest', 'EDW_DATAVAULT_DEV');
CALL TOOLS_DB.VAULTSPEED_QA.VAULTSPEED_INVENTORY('EDW', 'EDW_DATAVAULT_UAT', 'latest', 'EDW_DATAVAULT_UAT');
CALL TOOLS_DB.VAULTSPEED_QA.VAULTSPEED_INVENTORY('EDW', 'EDW_DATAVAULT_PROD', 'latest', 'EDW_DATAVAULT_PROD');
-- Without lineage and history (about 100 requests):
CALL TOOLS_DB.VAULTSPEED_QA.VAULTSPEED_INVENTORY('EDW', 'EDW_DATAVAULT_DEV', '164', 'EDW_DATAVAULT_DEV', NULL, FALSE, FALSE);
```

A successful call returns the run ID, counts, and snapshot location. A failed collection or transformation raises an error and inserts no run row. Each call fetches a fresh snapshot.

## 8. Query the results

List successful runs:

```sql
SELECT RUN_ID, COLLECTED_AT,
       DOCUMENT:context:data_vault_name::VARCHAR AS DATA_VAULT_NAME,
       DOCUMENT:context:dv_release_number::VARCHAR AS DV_RELEASE,
       DOCUMENT:context:bv_release_name::VARCHAR AS BV_RELEASE,
       DOCUMENT:counts AS COUNTS,
       DOCUMENT:release_history AS RELEASE_HISTORY
FROM TOOLS_DB.VAULTSPEED_QA.INVENTORY_RUNS
ORDER BY COLLECTED_AT DESC;
```

`DOCUMENT:tables` holds one array per CSV file of the command-line export
(`expected_objects`, `object_sources`, `hub_group_members`, `object_relationships`,
`review_objects`, `object_history`, `delta_generations`, `source_overview_names`, `field_dictionary`),
with the same column names. The views below flatten the most recent run of each
Data Vault and release; drop the `LATEST_RUNS` join to see every run.

```sql
CREATE OR REPLACE VIEW TOOLS_DB.VAULTSPEED_QA.LATEST_RUNS AS
SELECT RUN_ID, COLLECTED_AT, DOCUMENT
FROM TOOLS_DB.VAULTSPEED_QA.INVENTORY_RUNS
QUALIFY ROW_NUMBER() OVER (
    PARTITION BY DOCUMENT:context:data_vault_name, DOCUMENT:context:dv_release_number
    ORDER BY COLLECTED_AT DESC) = 1;

-- Every table as rows of VARIANT, for ad hoc use.
CREATE OR REPLACE VIEW TOOLS_DB.VAULTSPEED_QA.INVENTORY_ROWS AS
SELECT r.RUN_ID, t.key::VARCHAR AS TABLE_NAME, x.value AS ROW_DATA
FROM TOOLS_DB.VAULTSPEED_QA.LATEST_RUNS r,
     LATERAL FLATTEN(INPUT => r.DOCUMENT:tables) t,
     LATERAL FLATTEN(INPUT => t.value) x;

CREATE OR REPLACE VIEW TOOLS_DB.VAULTSPEED_QA.EXPECTED_OBJECTS AS
SELECT RUN_ID,
       ROW_DATA:data_vault_name::VARCHAR AS DATA_VAULT_NAME,
       ROW_DATA:dv_release_number::VARCHAR AS DV_RELEASE_NUMBER,
       ROW_DATA:bv_release_number::VARCHAR AS BV_RELEASE_NUMBER,
       ROW_DATA:database_name::VARCHAR AS DATABASE_NAME,
       ROW_DATA:schema_name::VARCHAR AS SCHEMA_NAME,
       ROW_DATA:object_name::VARCHAR AS OBJECT_NAME,
       ROW_DATA:object_type::VARCHAR AS OBJECT_TYPE,
       ROW_DATA:layer::VARCHAR AS LAYER,
       ROW_DATA:vaultspeed_type::VARCHAR AS VAULTSPEED_TYPE,
       ROW_DATA:tab_dv_vs_id::NUMBER AS TAB_DV_VS_ID,
       TRY_TO_NUMBER(ROW_DATA:tab_dv_id::VARCHAR) AS TAB_DV_ID,
       TRY_TO_NUMBER(ROW_DATA:tab_dv_business_view_id::VARCHAR) AS TAB_DV_BUSINESS_VIEW_ID,
       ROW_DATA:underlying_schema::VARCHAR AS UNDERLYING_SCHEMA,
       ROW_DATA:underlying_object::VARCHAR AS UNDERLYING_OBJECT,
       ROW_DATA:bdv_view_names::VARCHAR AS BDV_VIEW_NAMES,
       ROW_DATA:basis_type::VARCHAR AS BASIS_TYPE,
       ROW_DATA:incr_source_objects::VARCHAR AS INCR_SOURCE_OBJECTS,
       ROW_DATA:stg_objects::VARCHAR AS STG_OBJECTS
FROM TOOLS_DB.VAULTSPEED_QA.INVENTORY_ROWS
WHERE TABLE_NAME = 'expected_objects';

CREATE OR REPLACE VIEW TOOLS_DB.VAULTSPEED_QA.OBJECT_HISTORY AS
SELECT RUN_ID,
       ROW_DATA:data_vault_name::VARCHAR AS DATA_VAULT_NAME,
       ROW_DATA:dv_release_number::VARCHAR AS DV_RELEASE_NUMBER,
       ROW_DATA:schema_name::VARCHAR AS SCHEMA_NAME,
       ROW_DATA:object_name::VARCHAR AS OBJECT_NAME,
       ROW_DATA:object_type::VARCHAR AS OBJECT_TYPE,
       ROW_DATA:vaultspeed_type::VARCHAR AS VAULTSPEED_TYPE,
       ROW_DATA:history_status::VARCHAR AS HISTORY_STATUS,
       TRY_TO_NUMBER(ROW_DATA:tab_dv_id::VARCHAR) AS TAB_DV_ID,
       ROW_DATA:related_object::VARCHAR AS RELATED_OBJECT,
       ROW_DATA:first_release::VARCHAR AS FIRST_RELEASE,
       ROW_DATA:last_release::VARCHAR AS LAST_RELEASE
FROM TOOLS_DB.VAULTSPEED_QA.INVENTORY_ROWS
WHERE TABLE_NAME = 'object_history';

-- Delta generations: each _V<generation_id> backup table comes from one of these.
-- Every run lists the whole project's deltas, so keep one row per generation.
CREATE OR REPLACE VIEW TOOLS_DB.VAULTSPEED_QA.DELTA_GENERATIONS AS
SELECT DISTINCT
       ROW_DATA:generation_id::NUMBER AS GENERATION_ID,
       ROW_DATA:backup_suffix::VARCHAR AS BACKUP_SUFFIX,
       ROW_DATA:delta_data_vault_name::VARCHAR AS DELTA_DATA_VAULT_NAME,
       TRY_TO_TIMESTAMP_NTZ(ROW_DATA:generation_time::VARCHAR) AS GENERATION_TIME,
       ROW_DATA:deploy_status::VARCHAR AS DEPLOY_STATUS,
       ROW_DATA:generation_info::VARCHAR AS GENERATION_INFO
FROM TOOLS_DB.VAULTSPEED_QA.INVENTORY_ROWS
WHERE TABLE_NAME = 'delta_generations';

-- Retired in place: hubs and links with status D, plus catalog objects the release does not generate.
CREATE OR REPLACE VIEW TOOLS_DB.VAULTSPEED_QA.RETIRED_OBJECTS AS
SELECT RUN_ID,
       ROW_DATA:data_vault_name::VARCHAR AS DATA_VAULT_NAME,
       ROW_DATA:dv_release_number::VARCHAR AS DV_RELEASE_NUMBER,
       ROW_DATA:object_name::VARCHAR AS OBJECT_NAME,
       ROW_DATA:category::VARCHAR AS CATEGORY,
       ROW_DATA:object_id::VARCHAR AS OBJECT_ID,
       ROW_DATA:detail::VARCHAR AS DETAIL
FROM TOOLS_DB.VAULTSPEED_QA.INVENTORY_ROWS
WHERE TABLE_NAME = 'review_objects'
  AND ROW_DATA:category::VARCHAR IN ('retired_in_place', 'release_object_not_generated');
```

### Reference classification query

This query classifies every table and view in one environment's RDV and BDV
schemas against the latest run for that environment's Data Vault, applying the
rules in order; the first match wins. Replace the database and Data Vault names.
The categories follow the cleanup review (A expected, B retired in place, C
removed earlier, D old name of a renamed object, E delta backup, F migration work
table, G not VaultSpeed). It is a starting point: check its results against
your own knowledge of each environment before acting on them.

```sql
SET (DB, DV) = ('EDW_DATAVAULT_DEV', 'EDW_DATAVAULT_DEV');
SET TABLES_VIEW = $DB || '.INFORMATION_SCHEMA.TABLES';

WITH actual AS (
    SELECT TABLE_SCHEMA AS SCHEMA_NAME, TABLE_NAME AS OBJECT_NAME,
           IFF(TABLE_TYPE = 'VIEW', 'VIEW', 'BASE TABLE') AS OBJECT_TYPE, ROW_COUNT
    FROM IDENTIFIER($TABLES_VIEW)
    WHERE TABLE_SCHEMA IN (SELECT DISTINCT SCHEMA_NAME FROM TOOLS_DB.VAULTSPEED_QA.EXPECTED_OBJECTS
                           WHERE DATA_VAULT_NAME = $DV AND LAYER IN ('RDV', 'BDV'))
),
expected AS (SELECT * FROM TOOLS_DB.VAULTSPEED_QA.EXPECTED_OBJECTS WHERE DATA_VAULT_NAME = $DV),
history AS (SELECT * FROM TOOLS_DB.VAULTSPEED_QA.OBJECT_HISTORY WHERE DATA_VAULT_NAME = $DV),
retired AS (SELECT DISTINCT OBJECT_NAME FROM TOOLS_DB.VAULTSPEED_QA.RETIRED_OBJECTS WHERE DATA_VAULT_NAME = $DV),
deltas AS (SELECT * FROM TOOLS_DB.VAULTSPEED_QA.DELTA_GENERATIONS)
SELECT a.SCHEMA_NAME, a.OBJECT_NAME, a.OBJECT_TYPE, a.ROW_COUNT,
       CASE
           WHEN a.OBJECT_NAME LIKE '%\\_DO\\_NOT\\_USE' ESCAPE '\\' THEN '0 already deprecated'
           WHEN e.OBJECT_NAME IS NOT NULL THEN 'A expected'
           WHEN r.OBJECT_NAME IS NOT NULL OR h.HISTORY_STATUS = 'retired_in_place' THEN 'B retired in place'
           WHEN h.HISTORY_STATUS = 'retired_in_place_inferred'
               THEN 'B retired in place with ' || h.RELATED_OBJECT || ' (inferred from the name)'
           WHEN d.GENERATION_ID IS NOT NULL
               THEN 'E delta backup from ' || d.DELTA_DATA_VAULT_NAME || ' delta ' || d.GENERATION_ID
                    || ' of ' || TO_VARCHAR(d.GENERATION_TIME::DATE)
           WHEN REGEXP_LIKE(a.OBJECT_NAME, '.*_V[0-9]+(_DELETE)?')
               THEN 'review: _V suffix without a known delta'
           WHEN a.OBJECT_NAME LIKE 'TMP\\_%' ESCAPE '\\' AND a.SCHEMA_NAME LIKE '%RDV%' THEN 'F migration work table'
           WHEN h.HISTORY_STATUS = 'renamed' THEN 'D old name of ' || h.RELATED_OBJECT
           WHEN h.HISTORY_STATUS = 'merged_into_group' THEN 'D source hub merged into ' || h.RELATED_OBJECT
           WHEN h.HISTORY_STATUS = 'renamed_inferred'
               THEN 'D old name of ' || h.RELATED_OBJECT || ' (inferred from the name)'
           WHEN h.HISTORY_STATUS = 'absent_seen_in_earlier_release'
               THEN 'C removed earlier, or B (last in release ' || h.LAST_RELEASE || ')'
           WHEN h.HISTORY_STATUS IS NOT NULL THEN 'review: ' || h.HISTORY_STATUS
           ELSE 'G not VaultSpeed'
       END AS CATEGORY,
       h.LAST_RELEASE, e.BDV_VIEW_NAMES
FROM actual a
LEFT JOIN expected e ON e.SCHEMA_NAME = a.SCHEMA_NAME AND e.OBJECT_NAME = a.OBJECT_NAME
                    AND e.OBJECT_TYPE = a.OBJECT_TYPE
LEFT JOIN history h ON h.SCHEMA_NAME = a.SCHEMA_NAME AND h.OBJECT_NAME = a.OBJECT_NAME
                   AND h.OBJECT_TYPE = a.OBJECT_TYPE
LEFT JOIN retired r ON r.OBJECT_NAME = a.OBJECT_NAME AND a.OBJECT_TYPE = 'BASE TABLE'
LEFT JOIN deltas d ON a.OBJECT_TYPE = 'BASE TABLE'
                  AND d.GENERATION_ID = TRY_TO_NUMBER(REGEXP_SUBSTR(a.OBJECT_NAME, '_V([0-9]+)(_DELETE)?$', 1, 1, 'e', 1))
ORDER BY CATEGORY, a.SCHEMA_NAME, a.OBJECT_NAME;
```

The API gives a retired-in-place status for hubs and links only. Satellites of a
retired hub or link are matched by name (`retired_in_place_inferred`); a satellite
retired on its own, or one whose name does not follow its parent's, shows as
`C removed earlier, or B`: decide from its parent and row counts. Satellites of a
renamed hub or link are matched to their current name the same way (`renamed_inferred`).
A delta backup is confirmed when its `_V<number>` is a delta generation of the project,
including backups of tables VaultSpeed has since removed; the category names the Data
Vault the delta ran for, which should be this database's own. A `_V` name with no matching
delta is left for review. Compare a backup's row count with its base table before dropping
it. The query lists objects; it changes nothing.

Object names are uppercase as VaultSpeed creates them, including business views whose VaultSpeed business name has lowercase letters.

To use a run's raw snapshot outside Snowflake, download `raw.zip` from the stage (`GET` in SnowSQL or the Snowsight stage browser), unzip it, and replay it with the command-line script: `--snapshot-dir raw` (add `--no-source-lineage` if the run did not include lineage, and `--release-history` if it did include history).

## 9. Validate and operate

For the first deployment, run against a known release and compare the result with a command-line export of the same release (for example `--layers RDV,BDV --release-history`): row counts per table, `basis_type` counts, review records, and the selected DV/BV identities. The procedure and these views have not yet been run in a Snowflake account, so check them before relying on them. Check that invalid credentials or an invalid release fail without adding a run. Confirm that an operator can invoke the procedure without direct Secret access, and that the snapshot zip appears in the stage.

## Inventory scope

Running in Snowflake does not change the script's interpretation of VaultSpeed metadata. The inventory lists RDV tables, BDV tables for links across sources, generated business views, the BV temp tables for links-across-sources satellites, and the FMC load-control tables. It does not establish that the selected release was deployed or authorize object deletion.

STG/EXT/INI/MTD source layers (including temp tables placed in staging schemas), PIT/bridge/Studio custom outputs, procedures, sequences, tasks, and column-level lineage are outside this inventory.
