# Connection diagnostics: 3.7.1.dev7

This development build exposes `get_connection_diagnostics()` and the Home Assistant config-entry Download diagnostics hook. Both read local counters without contacting the spa. Hot Tub Manager dev.24 also displays an allowlisted subset in its planner card.

## Checking the loaded version

After successful setup, the spa device has a diagnostic sensor named **Spa Client version**. It reports the version imported by the running Home Assistant process and remains readable if the gateway subsequently disconnects. It does not use the HACS release label or Balboa firmware version. Updating files requires a Home Assistant restart before this sensor can report the new build.

If setup cannot finish, the sensor has not been loaded. The setup retry message and downloaded integration diagnostics still identify the loaded build. For example, `Spa Client 3.7.1.dev7 could not start (connect_error: ConnectionRefusedError)` distinguishes a refused TCP connection from a timeout or a failed initialization response. The warning log also includes the TCP exception class without its message or network address.

## Reading the result

The diagnostics envelope has a `status` field:

| Status | Meaning |
| --- | --- |
| `available` | Health read from the current client. Check the connection fields to determine whether the spa is connected. |
| `setup_retry` | Frozen health snapshot from the last failed setup attempt, captured before its connection was closed. |
| `not_loaded` | No client or failed-attempt snapshot is available. |
| `unavailable` | The local health getter or saved snapshot could not be read. |

For `setup_retry`, all connection values describe the moment the attempt failed: ages do not keep increasing, and `tcp_open` does not describe a connection still left open. Cleanup closes the stream and removes the client and tasks. The next setup attempt replaces this snapshot; a successful attempt returns live diagnostics again. Only one failed-attempt snapshot is kept per entry, in memory.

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

Counters reset when Home Assistant restarts or the Spa Client instance is recreated, including each Home Assistant setup retry. They are not totals across a prolonged startup outage. The diagnostics payload supplied by this integration excludes configuration, network addresses, MAC addresses, raw packets and exception messages. It is deliberately not a full dump of the client object.

## Transport behavior

After an initial connection or reconnect, the client immediately sends its existing read-only fault-log request with a bounded write drain. It no longer waits for the 30-second keepalive interval before the first request, which could exceed the reader's five-second silence timeout. The normal reader remains responsible for incoming frames; a missing fault-log response alone does not terminate a stream that continues to provide valid status.

Read, write and initialization deadlines remain bounded. Errors from an old reader or writer cannot close a replacement connection. Expected unload/close and cancellation invalidate physical freshness without adding an outage. During unload, background tasks are cancelled, the original writer is closed and awaited within its existing deadline, then those tasks are collected. This prevents a cancelled read from discarding the writer before its close wait. Native command encoding, filtering and the public entity controls are unchanged.

## Verification and limits

The standalone Python tests use loopback TCP, independently encoded frames and narrow Home Assistant stand-ins. They cover a gateway that waits for the first request, a reconnect, continuous status without fault-log replies, partial frames, expired requests, cancellation, stale transports, packet freshness and diagnostics privacy. Dev7 also covers retained setup failures, successful retry replacement, the original writer's close wait, and runtime version availability during a gateway disconnect. These tests do not replace testing the complete installed Home Assistant runtime or measuring long gateway outages during normal operation.

The shutdown ordering defect was reproduced in tests. It has not been established as the cause of the prolonged `connect_error` outage observed before this change. Recovery and a later successful Home Assistant restart demonstrate that communication can work, but do not identify whether that earlier failure came from Wi-Fi, routing, the gateway, or another connection condition. Dev7 leaves retry timing unchanged and makes future incidents easier to distinguish.

For HACS repository validation, leave the validator enabled. A repository with Issues disabled fails its `issues` check even if topics, license, brand assets and the integration manifest pass. Enable Issues in the fork's repository settings to resolve that metadata check.

Dev.2 also adds packet-derived thermal and native-mode evidence. The connection counter contract is unchanged; the runtime version distinguishes the new measurements from dev.1.
