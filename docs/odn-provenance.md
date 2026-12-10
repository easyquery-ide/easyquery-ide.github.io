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

ODN had no tracked `NOTICE` file at that revision. Record further copied components and modifications here before distributing them.

The captured-result CSV endpoint follows ODN's artifact-download workflow but is independently implemented for EasyQuery's encrypted JSON snapshots. ODN's worker uses Arrow CSV for Arrow artifacts; that implementation was not copied because the storage format differs.
