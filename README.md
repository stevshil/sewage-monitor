# Live Sewage Discharge

This project publishes Southern Water release data for SANDGATE GRANVILLE
PARADE and SEABROOK. It queries the public ReleaseHistory FeatureServer
directly, including ongoing releases, and writes the results to JSON every
hour. Scheduled runs collect the previous 72 hours; local runs collect five
days.

Writes json to:
- https://stevshil.github.io/sewage-monitor/sewage.json
