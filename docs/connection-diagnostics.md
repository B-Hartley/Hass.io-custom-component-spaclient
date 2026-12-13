# Connection diagnostics: 3.4.1.dev2

This development build exposes `get_connection_diagnostics()` and the Home Assistant config-entry Download diagnostics hook. Both read local counters without contacting the spa. Hot Tub Manager dev.24 also displays an allowlisted subset in its planner card.

## Reading the result

| Field | Meaning |
| --- | --- |
| `client_version` | Version of the loaded Python build. It matches `manifest.json`; it is independent of the installer's release label. |
| `tcp_open` | A stream writer exists and has not begun closing. This alone is not evidence of valid spa status. |
| `status_connected` | The current connection has an accepted status receipt that has not been invalidated. Check `status_age_seconds` for its age. |
| `attempts` | TCP connection attempts since this client instance was created. |
| `tcp_failures` | Failed TCP opens, including connection timeouts. |
| `status_losses` | Detected transport failures after accepted status; intentional close or reader cancellation does not count. |
| `last_tcp_error_type` | Class of the last failed TCP open, without its error message or address. It is historical and can remain after recovery. |
| `last_disconnect_reason` | Bounded label for the last detected transport or initialization failure. It can remain after recovery. |
| `outage_seconds` | Time since the first detected failure in the current outage. Cleared by accepted status or intentional close. A failed initial status read starts an outage even if TCP opened successfully. |
| `status_age_seconds` | Time since the latest accepted status packet, or `null` when invalidated. Repeated identical packets refresh the receipt. |

Reason labels are `connect_error`, `read_timeout`, `read_eof`, `read_error`, `write_error`, `write_timeout`, `request_timeout`, `validation_timeout` and `status_timeout`. They distinguish failure stages; a timeout or TCP failure does not by itself prove a Wi-Fi, routing, gateway or firmware cause.

Counters reset when Home Assistant restarts or the Spa Client instance is recreated. The diagnostics payload supplied by this integration excludes configuration, network addresses, MAC addresses, raw packets and exception messages. It is deliberately not a full dump of the client object.

## Transport behavior

After an initial connection or reconnect, the client immediately sends its existing read-only fault-log request with a bounded write drain. It no longer waits for the 30-second keepalive interval before the first request, which could exceed the reader's five-second silence timeout. The normal reader remains responsible for incoming frames; a missing fault-log response alone does not terminate a stream that continues to provide valid status.

Read, write and initialization deadlines remain bounded. Errors from an old reader or writer cannot close a replacement connection. Expected unload/close and cancellation invalidate physical freshness without adding an outage. Native command encoding, filtering and the public entity controls are unchanged.

## Verification and limits

The standalone Python tests use loopback TCP, independently encoded frames and narrow Home Assistant stand-ins. They cover a gateway that waits for the first request, a reconnect, continuous status without fault-log replies, partial frames, expired requests, cancellation, stale transports, packet freshness and diagnostics privacy. They do not replace testing the complete installed Home Assistant runtime or measuring long gateway outages during normal operation.

For HACS repository validation, leave the validator enabled. A repository with Issues disabled fails its `issues` check even if topics, license, brand assets and the integration manifest pass. Enable Issues in the fork's repository settings to resolve that metadata check.

Dev.2 also adds packet-derived thermal and native-mode evidence. The connection counter contract is unchanged; the runtime version distinguishes the new measurements from dev.1.
