# Architecture and API

```mermaid
flowchart LR
    RX[Receive-only SDR] --> DSP[RF analysis]
    DSP --> Q[Observation quality and provenance]
    Native[Native Wi-Fi and scoped BLE] --> Q
    Model[Compatible IQ inference] --> Q
    Pos[Receiver location] --> Q
    Q --> Spatial[Conditional area and relative guidance]
    Q --> Web[Local Rescue OS map]
    Spatial --> Web
```

`apps/api/server.py` serves the local API and the single operational page. The SDR engine binds observation windows to the hardware owner and reports failures and measured readbacks. Observation evidence tracks acquisition time and quality. The experiment engine separates measurements, calibration and evaluation. The localization engine produces conditional outputs and abstains when its inputs are insufficient.

| Method | Route | Request or result |
|---|---|---|
| GET | `/api/operation` | Operational snapshot with receiver and positioning, track, SDR state and latest current capture, antenna profile state, native sensors, model status and mission data |
| POST | `/api/operation/start` | Empty JSON object. Start local observation with the selected receiver |
| POST | `/api/operation/stop` | Empty JSON object. Stop the operational observation |
| POST | `/api/sdr/receiver` | `{"receiver":"b200mini"}` or `{"receiver":"pluto"}` while stopped |
| POST | `/api/operation/ble` | `{"consent":true}` for the configured permitted laboratory scope |
| POST | `/api/operation/calibration` | `{"known_distance_m":2.0}` while active. Declares the independently measured distance for a later eligible Wi-Fi reading |
| GET | `/api/lab/antenna-profiles` | Antenna profile inventory and available configuration information |
| GET | `/api/search-missions/report?format=html&id=<mission-id>` | Local scientific report for a retained mission |

The API uses JSON unless the route specifies another output. HTTP error responses include a message. Software tests check route and provenance behavior without a radio. Captures used for geographic interpretation require a matching receiver and time window. Gap duration, sampling duty cycle and instantaneous bandwidth answer different questions. Do not expose the uncredentialed loopback service on a public interface.
