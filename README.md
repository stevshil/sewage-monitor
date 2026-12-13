# Live Sewage Discharge

This project publishes Southern Water release data for SANDGATE GRANVILLE
PARADE and SEABROOK. It queries the public ReleaseHistory FeatureServer
directly, including ongoing releases, and writes the results to JSON every
hour. Scheduled runs collect the previous 72 hours; local runs collect five
days.

Writes json to:
- https://stevshil.github.io/sewage-monitor/sewage.json

## AWS Lambda

The SAM template runs the scraper hourly in a Lambda container and uploads
`sewage.json` to an existing S3 bucket. The bucket name and object key are
configurable; the default key is `sewage.json`.
The GitHub Actions workflow remains available for manually publishing to
GitHub Pages; its hourly schedule is handled by Lambda instead.

Deploy with the AWS SAM CLI and Docker installed:

```sh
sam build
sam deploy --guided
```

When prompted, set `S3BucketName` to the destination bucket and optionally set
`S3ObjectKey` to a key such as `reports/sewage.json`. The Lambda execution role
is limited to writing that object. Keep the function out of a private VPC without
internet egress so it can reach the Southern Water site.

To invoke the handler outside the scheduled deployment, configure `S3_BUCKET`
and optionally `S3_KEY` (`sewage.json` by default). Collection or upload errors
are raised so failed runs do not overwrite the S3 object with an empty report.
