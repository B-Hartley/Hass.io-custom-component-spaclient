# Physical status snapshot API
The optional read-only `get_control_status_snapshot()` method returns a physical packet sequence, process monotonic receipt time, Celsius target, range limits, connected status, scale and range name. Identical valid packets update freshness; disconnect and failed status parsing invalidate it. The getter requires initialized limits and Celsius scale. It does not guarantee command causality or freshness by itself; consumers must compare age and sequence before and after sending a command, and reject unavailable or unsupported states. No existing entity APIs or command encoding are changed. No new polling or network connection is introduced.


Upstream v3.6 integration: push notifications remain change-driven; repeated valid status frames refresh the control heartbeat without notifying entities. Upstream protocol corrections and reconnect behavior are retained. The dedicated upstream Tests workflow runs the fork regression suite as well.
