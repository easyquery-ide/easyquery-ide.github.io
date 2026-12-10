# ODN source provenance

The project team confirmed on 2026-12-09 that it is the same team as ODN and authorized reuse of its work. The upstream [Apache-2.0 license](../licenses/odn-Apache-2.0.txt) is retained here. The owner has adopted [Apache-2.0](../LICENSE) for EasyQuery; review third-party dependencies and assets independently.

| Upstream source | Revision | EasyQuery destination | Changes |
| --- | --- | --- | --- |
| `backend/src/odn/platform/policy/sql_policy.py` | ODN `f36ce0cca710588bbcca96c40e4ee508bc78e9a3` | [SQL policy](../backend/src/easyquery/policy/sql_policy.py) | Relocated to EasyQuery package; formatting may change, behavior intended to remain the same. |
| `backend/tests/policy/test_sql_policy.py` | ODN `f36ce0cca710588bbcca96c40e4ee508bc78e9a3` | [SQL policy tests](../backend/tests/policy/test_sql_policy.py) | Import adapted to EasyQuery package; formatting may change. |
| `backend/src/odn/tenancy/oidc.py` | ODN `f36ce0cca710588bbcca96c40e4ee508bc78e9a3` | [OIDC verifier](../backend/src/easyquery/identity/oidc.py) | Removed ODN-specific settings, demo issuer and builder; verifier behavior retained. Formatting may change. |
| `backend/tests/tenancy/test_oidc.py` | ODN `f36ce0cca710588bbcca96c40e4ee508bc78e9a3` | [OIDC tests](../backend/tests/identity/test_oidc.py) | Import adapted to EasyQuery package; formatting may change. |
| `backend/src/odn/platform/egress.py` | ODN `f36ce0cca710588bbcca96c40e4ee508bc78e9a3` | [Destination approval](../backend/src/easyquery/egress.py) | Relocated; docstring explains the requirement to pin connections and verify TLS hostname. |
| `backend/tests/platform/test_mysql_connector.py` | ODN `f36ce0cca710588bbcca96c40e4ee508bc78e9a3` | [Destination tests](../backend/tests/test_egress.py) | Adapted destination approval cases to test the reusable guard without the MySQL connector. |
| `frontend/app/components/SqlEditor.tsx`, `frontend/lib/sqlSyntax.ts`, `frontend/lib/sqlDiff.ts` | ODN `8ae8da0cd9bd0d7078fe83b2232c6aa5c5b563d5` | [SQL editor](../frontend/src/components/SqlEditor.tsx), [dialects](../frontend/src/lib/sqlSyntax.ts), [diff helpers](../frontend/src/lib/sqlDiff.ts) | Reused ODN's CodeMirror editor and helpers; adjusted imports, TypeScript parameter properties and placeholder text for EasyQuery. AI controls are not enabled in the workspace. |
| `frontend/app/themes/odn.css`, `frontend/app/globals.css`, `frontend/app/components/Explorer.tsx` | ODN `8ae8da0cd9bd0d7078fe83b2232c6aa5c5b563d5` | [Workspace styling](../frontend/src/App.css), [workspace](../frontend/src/components/Workspace.tsx) | Adapted the Elegant palette and workbench toolbar, editor and results presentation to the standalone IDE; existing IDE actions and authorization remain unchanged. |
| `backend/src/odn/platform/workspace/saved_queries.py`, `frontend/lib/savedSql.ts` | ODN `8ae8da0cd9bd0d7078fe83b2232c6aa5c5b563d5` | [Saved SQL helpers](../backend/src/easyquery/saved_sql.py), [name suggestion](../frontend/src/lib/savedSql.ts) | Adapted naming and table discovery; storage, access controls and version history use EasyQuery's tenant-aware database model. |
| `backend/src/odn/platform/connectors/bigquery.py` | ODN `8ae8da0cd9bd0d7078fe83b2232c6aa5c5b563d5` | [BigQuery connector](../backend/src/easyquery/connectors/bigquery.py) | Adapted dry-run and capped-job configuration; added credential endpoint validation, stable job IDs and worker execution. |

ODN had no tracked `NOTICE` file at that revision. Record further copied components and modifications here before distributing them.

The captured-result CSV endpoint follows ODN's artifact-download workflow but is independently implemented for EasyQuery's encrypted JSON snapshots. ODN's worker uses Arrow CSV for Arrow artifacts; that implementation was not copied because the storage format differs.
