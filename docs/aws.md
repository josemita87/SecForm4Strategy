# AWS

The AWS deployment runs the same services as the local stack, on serverless AWS resources in account `100118195151`, region `us-east-1`. Terraform under `infra/` defines all of it, and GitHub Actions builds the images and applies the Terraform.

## Overview

![AWS architecture](diagrams/aws-architecture.drawio.svg)

The batch path runs ECS tasks in the private subnets. The live path runs Lambda functions outside the VPC. Orange dashed outlines and lines depend on the switches ("Switches" below). The arrows between the batch tasks and SQS are logical: that traffic passes the NAT gateway, as the note in the private subnets states. [Network](#network) shows the routes.

Terraform state is in the bucket `secform4strategy-tfstate-<account>`, which `infra/bootstrap` creates. The backend locks the state with S3 native locking (`use_lockfile = true`). The root module `infra/envs/demo` calls ten modules:

| Module | Resources |
| --- | --- |
| `storage` | Data bucket `secform4strategy-data-<account>`, Glue database `secform4strategy`, Athena workgroup `secform4strategy`, one ECR repository per service, the monthly budget, and the Iceberg maintenance: nightly `VACUUM` schedules and Glue compaction ([Iceberg maintenance](#iceberg-maintenance)) |
| `network` | VPC, two public and two private subnets, internet gateway, S3 gateway endpoint, security group `secform4strategy-tasks`, and the NAT gateway while the batch path is switched on |
| `queues` | Five SQS queues, each with a dead-letter queue and a CloudWatch alarm, and the SNS topic `secform4strategy-queue-alerts` |
| `iam` | The ECS execution role, one task role per service, and one Lambda role per Lambda function |
| `ci` | The GitHub OIDC provider and the roles `secform4strategy-github-images`, `-plan` and `-apply` |
| `tasks` | The ECS cluster `secform4strategy`, one task definition per service, one log group per service |
| `retrain` | The `retrain` state machine and its weekly schedule |
| `live` | Six Lambda functions, the DynamoDB table `secform4strategy-seen`, the poller schedule, the `live-score` state machine and the EventBridge Pipe that starts it |
| `dashboard` | The CloudWatch dashboard `secform4strategy` |
| `site` | The site bucket, CloudFront distribution and password function, and the publisher Lambda with its triggers ([site.md](site.md)) |

The data bucket holds three prefixes:

- `warehouse/` holds the Iceberg tables. It is the location of the Glue database.
- `models/` holds the trained models.
- `athena-results/` holds Athena query results. Objects under it expire after 7 days.

The bucket blocks all public access and encrypts objects with SSE-S3. Its bucket policy denies every request that does not use TLS (`aws:SecureTransport` is false). Versioning is on. A deleted or overwritten object stays as a noncurrent version for 7 days, then expires. This covers the files that `VACUUM` and compaction delete. Incomplete multipart uploads expire after 1 day.

The Athena workgroup writes results to `athena-results/` and cancels any query that scans more than 1 GiB.

Each service has an ECR repository `secform4strategy/<service>`: `master-index`, `scraper`, `kafka-to-store`, `yahoo-connect`, `target`, `training`, `inference` and `site-publisher`. Tags are immutable, ECR scans each image on push, and each repository keeps its 5 newest images.

The budget `secform4strategy-monthly` is $10 per month. A budget only alerts; it does not cap spend. It sends an email when actual cost passes 50% of the budget, and when forecast cost passes 100%. The recipient is `alert_email` in the git-ignored `infra/envs/demo/terraform.tfvars`.

### Adapters in the Python code

The services choose their adapters from environment variables, as [configuration.md](configuration.md#backends-local-or-aws) describes:

| Setting | Local | AWS |
| --- | --- | --- |
| `QUEUE__BACKEND` | `kafka` | `sqs`, served by `SqsQueue` |
| `MODEL_STORE__BACKEND` | `local` | `s3`, served by `S3ModelStore` |
| `PYICEBERG_CATALOG__DEFAULT__TYPE` | `sql` (SQLite) | `glue` |

`SqsQueue` sends and receives JSON bodies on SQS standard queues, 10 messages per call. `ack` deletes the finished messages. A large receive or ack runs up to 10 calls at once on a thread pool (`workers`), so a batch of 10,000 messages takes 1,000 calls in about 100 rounds instead of 1,000 in a row.

`S3ModelStore.save` writes each model to a folder named after its training time, as `model.joblib` plus `model.meta.json`, and returns that folder name as the version. `save` does not change `latest.json`. `promote(version)` reads the version's metadata, then writes `latest.json`, which names that folder. `load` reads `latest.json` first, so a load never pairs a new model with old metadata. Earlier models stay in the bucket.

The live path adds three modules to `secform4strategy_clients`:

- `lambda_sqs` turns an SQS event into `Message` tuples. `batch_failures` returns the messages a handler did not finish, as the `batchItemFailures` response.
- `DynamoSeenKeys` records keys in a DynamoDB table and returns the ones it does not hold. Each item expires after `SEEN_DAYS` days.
- `SsmSettings` is a settings base class. If `SSM_PARAMETERS` is set, it reads the SSM parameters that variable names, in one call, when the settings are built.

## Batch path and live path

The system has two paths. Both use serverless compute, so nothing runs and nothing is billed between runs.

| | Batch path | Live path |
| --- | --- | --- |
| Work | Long, heavy jobs: the first full load of years of filings, then a weekly retrain on the new filings | One filing at a time, as SEC publishes it |
| Compute | ECS tasks on Fargate ARM64 | Lambda functions, on the same images |
| Trigger | Step Functions, started by EventBridge Scheduler | EventBridge Scheduler, then SQS, then an EventBridge Pipe |
| Why | Fargate has no run-time limit; Lambda stops a run after 15 minutes | Lambda runs as soon as an event arrives and bills per invocation; it trades the 15.1% of filings accepted in market hours at the same day's close |

### Batch path

One Step Functions state machine, `retrain`, runs six ECS tasks in order:

1. The master-index service publishes filings to `secform4strategy-filings`.
2. The scraper reads them and publishes transactions to `secform4strategy-transactions`.
3. The kafka-to-store service reads the transactions and upserts them into `BT4`.
4. The yahoo-connect service refreshes the prices of the tickers in the tables. It is the only writer of `P` ([Prices](#prices)).
5. The target service builds the labelled rows.
6. The training service saves a new model to `models/` in S3, and promotes it if it passes the gate.

Each step runs one Fargate ARM64 task in the cluster `secform4strategy`, in the private subnets, and waits for it to stop. The kafka-to-store service runs with 2 vCPU and 8 GB, because each Iceberg upsert loads and merges table rows. The cluster has Container Insights enabled, so CloudWatch shows each task's CPU and memory use. Each step runs on Fargate Spot first (`spot_steps`, every step in the demo environment). A failed Spot task, whether Spot reclaimed it or the code failed, is retried on Spot after 600 seconds, at most 2 times. The step then waits another 600 seconds and runs once more on the `FARGATE` launch type (On-Demand), with one retry. The `Catch` that starts this fallback takes every error, because a RunTask failure, such as no Spot capacity at launch, arrives as `AmazonECS.Unknown`, not `States.TaskFailed`. A real code failure therefore runs 5 times before the run fails, and its retries take about 40 minutes. Each Spot step has three states (`<step>`, `<step>-wait`, `<step>-on-demand`). With all six steps on Spot, the state machine has 18 states. A step left out of `spot_steps` runs On-Demand only, retried after 600 seconds at most 3 times. Every wait outlasts the 300-second SQS visibility timeout, so a rerun finds the unfinished messages. A reclaimed task loses only its in-flight batch: Iceberg commits are atomic, writes are upserts by key, and unacknowledged messages are delivered again. The services do not handle SIGTERM, so a longer `stopTimeout` would not help. Each task writes its logs to the log group `/secform4strategy/<service>`, kept 14 days.

EventBridge Scheduler starts `retrain` every Saturday at 06:00 UTC. The master-index service then runs with `MODE=recent` and `DAYS_BACK=7`: it reads the master indexes of the quarters that the last 7 days touch, and publishes only the filings of those 7 days. The schedule is enabled only while both `switched_on` and `weekly_retrain_enabled` are `true`.

The training task runs with `PROMOTE=gated`. Training saves each run's model, and promotes it only if every gate check passes ([training.md](training.md#promotion)). A model that fails the gate stays saved, and the previous model stays promoted. Training reads the promoted model's metadata for the gate, so its task role has `models-read` as well as `models-write`.

The batch scraper's task definition caps SEC requests at `SEC_MAX_RATE=5` per second. The live path uses at most 4.5 per second. Both send the same `User-Agent`, so together they stay under SEC's limit of 10 requests per second per client.

#### Run input

The input of a `retrain` run can override environment variables per step:

```json
{"overrides": {"<service>": {"<VARIABLE>": "<value>"}}}
```

The first full load is the same state machine, started once by hand with `MODE=historical`. It loads the last `YEARS` years of filings. It raises the scraper's cap to 8 per second, and kafka-to-store's commit size to 10,000 rows:

```json
{"overrides": {"master-index": {"MODE": "historical", "YEARS": "5"}, "scraper": {"SEC_MAX_RATE": "8"}, "kafka-to-store": {"BUFFER_SIZE": "10000"}}}
```

A run started by hand for a test sets `PROMOTE=never` for training. Training then saves the model and does not promote it, whatever the gate would decide:

```json
{"overrides": {"training": {"PROMOTE": "never"}}}
```

#### Throughput

| Step | Measured rate | Setting that sets it |
| --- | --- | --- |
| scraper | 6 to 7.8 filings per second | `SEC_MAX_RATE`, `FETCH_WORKERS=12`, `BUFFER_SIZE=200`, `RETRY_PAUSE=5` |
| kafka-to-store | About 40 seconds per 10,000-row batch at 0.5 vCPU, about 25 seconds at 2 vCPU; about 75 seconds per 30,000 rows, so about 400 rows per second whatever the batch size | The task's CPU up to one core; the per-row cleaning and upsert work runs on one core, so bigger batches do not raise the rate |

Most of kafka-to-store's batch time is the Iceberg upsert, not SQS. The upsert matches the batch's keys against the whole `BT4` table, so it slows as the table grows. Two writers to one Iceberg table conflict at commit: pyiceberg uses optimistic concurrency, so the second commit fails and retries. More kafka-to-store tasks therefore do not speed up the load, and neither does a larger `BUFFER_SIZE`, because the cost is per row.

The scraper downloads up to `FETCH_WORKERS` filings at once. SEC answers each request in about 0.5 seconds, so several requests in flight keep the rate near the cap. `EdgarClient` spaces request starts at least `1 / SEC_MAX_RATE` seconds apart across all threads.

The scraper runs with `EXIT_WHEN_EMPTY=true`. It stops at the first receive that waits its full poll timeout without a message. If any batch left a filing unacknowledged for retry, it exits non-zero, even when a later receive finished that filing, so the step can report failure for finished work. Step Functions then reruns it after 600 seconds.

The ECS task definitions read the secrets (the Alpaca keys and `SEC_USER_AGENT`) from SSM Parameter Store and pass them to the container as environment variables.

#### Revisions of a running run

A `retrain` run names exact task-definition revisions, for example `secform4strategy-kafka-to-store:3`, and keeps them until it ends. A new image or a changed environment makes Terraform register a new revision. The task definitions set `skip_destroy = true`, so Terraform leaves the old revision active, and a running run can still start tasks from it. ECS cannot start a task from an `INACTIVE` revision.

The images have a second limit. Each ECR repository keeps only its 5 newest images. If a service gets five newer images while a run still has to start it, ECR deletes the image the run's revision names, and that step fails. During a multi-day run, push at most four new images of a service whose step has not started.

#### The 5-year backfill

The run `backfill-5y` started on 2026-11-20 at 18:11 UTC, with the full-load input in "Run input". It ended `FAILED`:

1. The master-index and scraper services processed every filing. At the end, the `filings` queue and its dead-letter queue were empty.
2. The scraper exited non-zero although the work was done: a batch that hits a `RetryableError` sets the task's exit flag, and the flag stays set after a later receive finishes those filings.
3. Step Functions retried the scraper step. Each retry failed with `CannotPullContainerError`. The run's revision `scraper:3` named an image digest that ECR had already deleted, because the lifecycle rule then kept only 2 images per repository.
4. After its last retry, the run ended `FAILED`.

The remaining steps then ran on the latest revisions:

1. kafka-to-store, with 2 vCPU, 8 GB and `BUFFER_SIZE=30000`.
2. yahoo-connect.
3. target.
4. training, with `PROMOTE=never`. The model is then promoted with `scripts/promote_model.sh` ([training.md](training.md#manual-promotion-and-rollback)).

The target service then rebuilt `RT4` with the label guards, on its configured 2 vCPU and 16 GB in about 1.5 minutes: 215,273 labelled rows. Revision 13 of the training task, overridden to 16 vCPU and 32 GB, trained the classifier on it in about 16 minutes, with `PROMOTE=never`. `scripts/promote_model.sh` promoted model `20261122T224917Z` ([training.md](training.md#5-year-results)).

A pinned revision works only while ECR still holds its image. For this reason each repository now keeps 5 images, and "Revisions of a running run" limits the new images during a run.

### Live path

The live path runs the batch services as Lambda functions, on the same images, scoped to the tickers of each new filing:

1. EventBridge Scheduler invokes `secform4strategy-live-master-index` every minute from 08:00 to 15:59 ET, Monday to Friday (`secform4strategy-live-poll`).
2. The master-index service reads the first page of SEC's current Form 4 feed. It sends the filings that `secform4strategy-seen` does not hold to `secform4strategy-live-filings`, then records them.
3. The scraper Lambda parses each filing and sends its transactions to `secform4strategy-live-transactions`.
4. The kafka-to-store service upserts the transactions into `BI4` and sends `{"tickers": [...]}` to `secform4strategy-live-tickers`.
5. The EventBridge Pipe `secform4strategy-live-tickers` starts one run of the state machine `secform4strategy-live-score` per batch of up to 10 messages.
6. `live-score` runs three Lambdas in order. Each step passes its output, unchanged, as the input of the next:
   1. yahoo-connect downloads the last 10 calendar days of daily bars of each ticker from Yahoo Finance. It returns `{"tickers": [...], "prices": [{"ticker", "date", "close_as_traded"}, ...]}`, one price per final bar. It reads and writes no table.
   2. target validates that input, builds the `BIR4` rows of the tickers with those prices, and returns `{"tickers": [...]}`.
   3. inference scores the rows and places Alpaca paper orders.

`AlpacaClient` accepts only a base URL on the host `paper-api.alpaca.markets`. Any other `ALPACA_BASE_URL` raises `ValueError` when the client is built, so the inference and site-publisher services cannot reach a live account.

A second schedule, `secform4strategy-live-catch-up`, invokes master-index at 07:55 ET, Monday to Friday, with `{"num_pages": 20}`. That poll reads 20 feed pages of 100 entries. The feed lists each filing once per filer, so 20 pages hold about 1,000 filings. Most Form 4s that arrive after the 15:59 poll are accepted from 16:00 to 22:00 ET, and some from 06:00 to 09:00 ET. The catch-up sends the new ones before the open, so inference places their orders for the open. It normally ends before the 08:00 poll starts. If the two overlap, a filing can be sent twice, and the downstream upserts and client order ids absorb the repeat. The `poll_schedule` variable of the `live` module holds both cron expressions, in `America/New_York` time, and the page count.

A third schedule, `secform4strategy-live-close-positions`, invokes `secform4strategy-live-close-positions` at 09:00 ET, Monday to Friday. It closes the shorts, as [Closing positions](#closing-positions) describes.

The three schedules are enabled while `live_enabled` is `true`, independently of `switched_on`: the live chain runs outside the VPC and needs no NAT gateway.

The Pipe starts `live-score` with `invocation_type = "FIRE_AND_FORGET"`, so it deletes the `live-tickers` messages once the run starts. A run that fails after its retries loses its tickers, and no dead-letter queue holds them. `REQUEST_RESPONSE` does not work with Standard workflows, and `live-score` is a Standard workflow because the site publisher reads its execution history.

The account's Lambda concurrency quota was raised from 10 to 1,000 executions on 2026-11-23; the live functions and the site publisher share it. [site.md](site.md#known-gaps) describes the risk and the fix.

| Function | Trigger | Settings |
| --- | --- | --- |
| master-index | Schedules: every minute 08:00 to 15:59 ET, and 20 pages at 07:55 ET, on weekdays | 512 MB, 120 s; `SEC_MAX_RATE=1`; `SEEN_DAYS=7` |
| scraper | `live-filings`, batches of 10 | 1024 MB, 120 s; at most 2 at a time, each at `SEC_MAX_RATE=2.25` with `FETCH_WORKERS=4` |
| kafka-to-store | `live-transactions`, batches of up to 100, waiting at most 5 s | 2048 MB, 240 s; at most 2 at a time |
| yahoo-connect | `live-score` | 1024 MB, 120 s; at most 3 at a time; no environment variables and no AWS permissions besides logs |
| target | `live-score` | 2048 MB, 180 s; at most 1 at a time |
| inference | `live-score` | 2048 MB, 180 s; `QTY=1`; shorts each row whose probability of a short winner is at least `PROBABILITY_CUTOFF=0.65`. This observation mode is below the model's validated `probability_cutoff` of 0.70, so the paper account places more orders. |
| close-positions | Schedule: 09:00 ET on weekdays | 512 MB, 60 s; the inference image with the handler `close_handler.handle`; `HOLDING_DAYS=30` (default) |

Each function runs `<service directory>/.venv/bin/python -m awslambdaric` with the handler `handler.handle`, or `src.handler.handle` for yahoo-connect and target, or `close_handler.handle` for close-positions. `awslambdaric` is the Lambda runtime interface client: it receives events from the Lambda service and calls the handler. Each handler sits beside the service's `main.py` and calls the same functions as the batch loop. The functions run outside the VPC, with `HOME=/tmp`, because the image's file system is read-only. Each function writes its logs to `/aws/lambda/secform4strategy-live-<service>`, kept 14 days.

The SQS triggers report partial batch failures. A handler returns the messages it did not finish in `batchItemFailures`, and SQS delivers only those again, after the 300-second visibility timeout.

Each `live-score` step is retried twice on `States.TaskFailed`, after 5 and 10 seconds. The inference service raises `RetryableError` when an order is left unplaced, so the step runs again. Each order carries the row key as `client_order_id`, so Alpaca rejects a duplicate. The inference service loads the latest model at each invocation, so a new weekly model takes effect immediately. It trades only fresh rows. In a session, a row is fresh when its latest filing was accepted within `MAX_SIGNAL_AGE_MINUTES` (default 60). Outside a session, and in its first 60 minutes, the 60 minutes count back from the last close, so every filing accepted since the close stays fresh until an hour after the open, even when the morning queue runs late. The inference service reads the sessions from Alpaca's market calendar, which includes holidays and early closes. The event carries tickers, so this rule keeps a ticker's older rows from trading late, for example after a retrain. In the session an order fills at once; outside it, Alpaca queues it for the open.

#### Closing positions

The close-positions function buys back each filled short with a market-on-close order. The training label exits at the first close on or after the entry day plus `DELTA_PERIOD` (30) calendar days, and the closer follows the same rule:

1. If Alpaca's market calendar has no session today (New York date), the closer places nothing.
2. It reads the account's orders submitted in the last `CLOSE_LOOKBACK_DAYS` (default 60), up to 500. A lot is a filled order on the strategy's side (`SIDE`, default `sell`) whose client order id is a row key, `<symbol>@...`.
3. A lot is due when today is on or after its fill date (New York) plus `HOLDING_DAYS` (default 30). A due date on a weekend or holiday rolls to the next session. A missed run catches up on the next session.
4. For each due lot, the closer places a market order with `time_in_force = cls` on the opposite side, for the lot's quantity. Its client order id is `close|<row key>`.

The closer skips a lot that already has a `close|<row key>` order. Alpaca accepts each client order id once, so a rerun places no order twice. A closing order that ended `canceled`, `expired` or `rejected` cannot be placed again under the same id: the closer logs an error, and the position must be closed by hand.

Per symbol, the closer never closes more shares than the open position holds on the strategy's side. It subtracts the closing orders that are still working, then fills the due lots oldest first; a lot beyond the position is skipped as `capped`. A symbol without a position, or with a position on the other side, is skipped. A position closed by hand is therefore never turned into a position on the other side. The closer reads no position that no lot explains.

The closer handles order errors like the inference service. An `UntradableError` or `PermanentError` is logged and the lot is dropped for the day. A `RetryableError` makes the handler raise after the other lots are placed, so Lambda's two asynchronous retries run it again. A lot that stays open is still due on the next weekday's run. Every decision is logged in `/aws/lambda/secform4strategy-live-close-positions`.

Alpaca rejects a `cls` order submitted between 15:50 and 19:00 ET ([Placing Orders](https://docs.alpaca.markets/docs/orders-at-alpaca)). Alpaca does not document the cutoff on early-close days. The exchange closing auction takes market-on-close orders until 10 minutes before an early close. The 09:00 run is hours before either cutoff.

#### Predictions

After the orders, the inference service appends one record per scored row to the Iceberg table `predictions_v1` (feature group `predictions`). The batch inference task writes the same records with `source = 'batch'` when it reads the feature store. The table has one key column, `key`, with the value `<source>|<model version>|<row key>`, for example `live|20261122T224917Z|TGT@2026-11-23T14:30Z`. A new model writes records under new keys. A retry and a later run that scores the same row with the same model append another record with the same key. The record with the latest `scored_at` per key is the current one.

`IcebergFeatureStore.append` reads no data files, so the time of a write does not grow with the table. An upsert would match the incoming keys against the stored rows, and the keys of every run span every data file, so each attempt would read the whole table.

Readers keep the latest record per key. In Athena:

```sql
SELECT *
FROM (
  SELECT *, row_number() OVER (PARTITION BY key ORDER BY scored_at DESC) AS n
  FROM predictions_v1
)
WHERE n = 1;
```

| Column | Value |
| --- | --- |
| `row_key` | The `BIR4` row key, `<ticker>@<next print>` |
| `ticker`, `accepted_at` | From the `BIR4` row |
| `probability`, `probability_cutoff`, `shorted` | The probability of a short winner, the cutoff, and whether the probability reached it |
| `model_version` | The model folder in `models/`, which is the training time |
| `source` | `live` or `batch` |
| `scored_at` | When the run started scoring; the feature group's event time |
| `run_id` | The Lambda request id; null for a batch run |
| `client_order_id` | The row key when the row was shorted, else null |
| `order_outcome` | `submitted`, `placed_before`, `untradable` (Alpaca does not trade or short the symbol), `rejected` (Alpaca refused the order for good for another reason), `failed` (left for a retry), or null when the row was not shorted |

The Alpaca order id is not stored. The client order id is unique in the account, and the Alpaca order list carries it, so readers join on it.

The write runs after the orders, also when some orders are left for a retry. If the write fails, the step fails and Step Functions retries it. The retry places no order twice, because Alpaca rejects a repeated client order id. It appends newer records for the same keys.

Several `live-score` runs can write the table at once, because the inference Lambda has no reserved concurrency. A reserved concurrency of 1 would make each run wait for the previous run's orders, and that delay is on the trading path. Instead, the writes rely on Iceberg's optimistic concurrency: the commit that loses a race fails, and `IcebergFeatureStore.append` reloads the table and appends again, up to 4 times. A lost commit wrote nothing, so the retry stores each row once.

The table is not partitioned. It grows by a few rows per run, so day partitions would hold only tiny files. Each append adds a snapshot and a small file. The table is in `compacted_tables` and `vacuumed_tables` ([Iceberg maintenance](#iceberg-maintenance)).

#### Measuring live performance

`make live-performance` prints how the live path performs on the paper account. It only reads. It runs `inference/src/measure.py` with the `secform4` profile and reads four sources:

- the `live` records of `predictions_v1`, one per row key (the latest `scored_at` wins),
- the latest 500 orders, closing orders included, and the open positions of the Alpaca paper account,
- the `RT4` label (`pct_change`) of each predicted row,
- the `label_return` saved with each model that scored a row.

The report shows:

| Line | Content |
| --- | --- |
| Live predictions | Rows scored, and rows at or above the probability cutoff |
| Paper shorts | Sell orders whose client order id is a predicted row key, how many filled, and the other sell orders in the account |
| P&L | `(fill price - mark) * qty` per filled short, and the total, in USD; one line per short. The mark is the fill price of the short's `close\|<row key>` order once it filled (`closed` is true, the P&L is realized), else the position's current price |
| Labelled rows | Predicted rows with an `RT4` label |
| Hit rate | The share of labelled rows at or above the cutoff whose `pct_change` is below the model's `label_return` |
| Base rate | The same share over every labelled row |
| Calibration | Per tenth of probability: labelled rows, mean probability, and share of short winners |

The label is the return from the row's next print to the first close at least 30 days after that day. `RT4` gets the label only when a retrain runs after that close. A hit rate therefore needs at least 30 days of live signals and a retrain after them. Until then the report prints `n/a`.

The same records are in Athena (workgroup `secform4strategy`, database `secform4strategy`). This query returns each live row once, with its label:

```sql
SELECT p.row_key, p.ticker, p.probability, p.shorted, p.order_outcome, r.pct_change
FROM (
  SELECT *, row_number() OVER (PARTITION BY row_key ORDER BY scored_at DESC) AS n
  FROM predictions_v1 WHERE source = 'live'
) p
LEFT JOIN rt4_v1 r ON r.key = p.row_key
WHERE p.n = 1
ORDER BY p.scored_at DESC;
```

target has a reserved concurrency of 1, because it is the single writer of `BIR4` (D25). yahoo-connect has a reserved concurrency of 3, so at most 3 runs download from Yahoo Finance at once, each one ticker after another. A `live-score` step that calls a function at its limit fails with `Lambda.TooManyRequestsException`. The step retries it up to 64 times, with waits from 5 seconds growing to at most 60 seconds, each drawn at random below that bound. The 64 waits add up to about 30 minutes on average, and to at most about 60 minutes, before the step fails. After the catch-up, the runs for the night's filings queue this way before the open.

The live Lambdas read their secrets from SSM themselves, because Lambda cannot put SSM parameters into environment variables. `SSM_PARAMETERS` names the parameters, for example `{"sec_user_agent": "/secform4strategy/sec-user-agent"}`, and `SsmSettings` reads them at cold start. The values never enter the Terraform state.

#### Cold starts

The first invocation of a function after about 5 to 15 minutes without one is a cold start: Lambda loads the image and runs the handler module's imports. The images are about 1 GB, and a first cold start exceeds Lambda's 10-second initialization limit. Lambda then runs the initialization again inside the invocation, and the invocation succeeds. Measured on the first invocations:

| Function | Cold invocation |
| --- | --- |
| scraper | 10 seconds |
| kafka-to-store | 45 seconds |
| yahoo-connect | 39 seconds |

Warm invocations take a few seconds. A filing that arrives after a quiet period therefore reaches inference about 1 to 2 minutes after the poll. Provisioned concurrency keeps an instance warm, at about $10 per month per function. It is off: the cold start is an accepted cost trade-off. Smaller images would shorten it.

### Prices

The batch yahoo-connect task is the only writer of the prices table `P`. It runs in the `retrain` state machine, so it refreshes `P` once a week while `switched_on` and `weekly_retrain_enabled` are `true`. The target task reads `P` right after it, in the same run. No live function and no other service reads or writes `P`.

The live path needs only the last as-traded close of each ticker before the filing. The adjusted `close`, which a split or dividend changes, is used only by the training labels. A ticker's adjusted prices therefore must be on one basis only when the target task reads them for training.

For each ticker, the task downloads the bars from 30 stored trading days back to today, and upserts the final ones. A split or dividend changes every earlier adjusted price of a ticker. The task detects one in two ways: a corporate action after the last stored day, or a changed ratio of adjusted to as-traded close on a stored day it downloaded again. It then downloads the ticker's history again, from its first stored day or from 15 years back if that is earlier. `IcebergFeatureStore.replace` deletes the ticker's rows in `P` and appends the new ones, in one Iceberg commit. A ticker whose reload returns no bars keeps its stored rows. A bar without a close is never stored, and a stored bar without a close makes the next refresh reload the ticker.

The delete rewrites only the data files whose statistics include a reloaded ticker. Measured on `P` on 2026-11-26:

| Replace | Data files rewritten | Size |
| --- | --- | --- |
| One ticker | About 50 of 772 | 4.5 MB |
| 50 random tickers, one batch of `BUFFER_SIZE=50` (worst case) | About 184 of 772 | 139 MB |

On a local copy of `P`, the replace of one ticker took 2.1 seconds. An upsert of the same history took 15.3 seconds there, and more than 170 seconds in a 2 GB Lambda. The upsert filters on the ticker's 3,770 keys, and above 200 values pyiceberg stops pruning files by statistics and reads all of `P`.

## Network

![AWS network](diagrams/aws-network.drawio.svg)

| Resource | Value |
| --- | --- |
| VPC `secform4strategy` | `10.0.0.0/16`, DNS support and DNS hostnames on |
| Public subnets `secform4strategy-public-0`, `-1` | `10.0.0.0/24`, `10.0.1.0/24`, one per availability zone |
| Private subnets `secform4strategy-private-0`, `-1` | `10.0.10.0/24`, `10.0.11.0/24`, one per availability zone |
| Public route table | `0.0.0.0/0` to the internet gateway |
| Private route table | S3 to the gateway endpoint; `0.0.0.0/0` to the NAT gateway only while `switched_on = true` |
| Security group `secform4strategy-tasks` | No inbound rules; all outbound traffic allowed |
| NAT gateway and Elastic IP | In `secform4strategy-public-0`, only while `switched_on = true` |

The subnets take the first two availability zones that AWS reports as available, which in this account are `use1-az1` and `use1-az2`. Fargate ARM64 is not available in `use1-az3`, so the module excludes that zone (`exclude_zone_ids`).

### Why the project has a VPC

The ECS tasks require it. Fargate runs a task only in `awsvpc` mode: each task gets a network interface in a subnet that the caller names, with a security group. The other services need no VPC:

| Component | In the VPC | Reason |
| --- | --- | --- |
| ECS Fargate tasks | Yes | Fargate requires a subnet and a security group for every task |
| Live Lambda functions | No | They read only regional AWS services and internet APIs. Outside the VPC they do not depend on the NAT gateway, so the live path works while the stack is dormant. Their outbound address is not fixed. |
| Site publisher Lambda | No | It reads only regional AWS services and internet APIs; outside the VPC it does not depend on the NAT gateway ([site.md](site.md#data-path)) |
| Step Functions, SQS, DynamoDB, S3, EventBridge, CloudFront | Not applicable | Regional or global services: clients reach them through endpoints, and IAM controls each request |

The ECS tasks run in the private subnets. They have no public IP address, and the security group accepts no inbound connections. Nothing on the internet can open a connection to them.

The live Lambda functions run outside the VPC, in the Lambda service's own network. They reach SEC EDGAR, Yahoo Finance, Alpaca and the AWS APIs directly, without the NAT gateway, and accept no inbound connections.

The public subnets hold only the NAT gateway. The NAT gateway gives the private subnets outbound access to the internet and to the AWS APIs other than S3. The batch tasks reach S3 through the S3 gateway endpoint, and SQS, the ECR API, SSM, Glue, CloudWatch Logs, SEC EDGAR and Yahoo Finance through the NAT gateway. No batch task calls Alpaca. The live inference Lambda places the Alpaca orders directly, from outside the VPC, and the site publisher reads the Alpaca account the same way.

The S3 gateway endpoint sits on the private route table. It carries all traffic from the private subnets to S3: the Iceberg data, the models and the image layers that ECR stores in S3. A gateway endpoint costs nothing, and S3 traffic through it does not pass the NAT gateway, so it adds no NAT data charges.

The NAT gateway exists only while the batch path is switched on (`switched_on = true`), because it bills about $1.08 per day whether or not traffic flows. While the batch path is dormant, the private subnets reach only S3. No task can run then: it cannot pull its image from ECR or read its secrets.

## Identity

The `iam` module creates three kinds of role:

| Role | Trusts | Used by | Permissions |
| --- | --- | --- | --- |
| `secform4strategy-execution` | `ecs-tasks.amazonaws.com` | The ECS agent, before the container starts | `AmazonECSTaskExecutionRolePolicy` (pull images from ECR, write CloudWatch logs), plus `ssm:GetParameters` on `/secform4strategy/*` |
| `secform4strategy-<service>` | `ecs-tasks.amazonaws.com` | The service's code in an ECS task | Only the queues and data that service uses, from `task_access` |
| `secform4strategy-live-<service>` | `lambda.amazonaws.com` | The service's code in a Lambda function | `AWSLambdaBasicExecutionRole` (CloudWatch Logs), plus the entries in `lambda_access` |

In ECS, the execution role reads the secrets from SSM and injects them as environment variables, so the task roles hold no SSM permission. The injection is per task definition: only the inference task definition names the Alpaca keys. The execution role can read every parameter under `/secform4strategy/*`, so on ECS that isolation rests on the task definitions, not on IAM. In Lambda, the function's own role reads them, so the Lambda roles that use secrets hold an SSM capability. The master-index and scraper services hold `read-secrets`. The inference and site-publisher services hold `read-alpaca-keys`, which covers only the two Alpaca keys.

### Access per service

`task_access` and `lambda_access` in `infra/envs/demo/main.tf` list, per service, the queues it sends to and receives from, and its capabilities. The `iam` module turns each entry into one inline policy `access` on the role. An entry without queues and capabilities gets no inline policy, because IAM rejects a policy without statements: the live yahoo-connect role can only write its logs.

| ECS task | Sends to | Receives from | Capabilities |
| --- | --- | --- | --- |
| master-index | `filings` | | |
| scraper | `transactions` | `filings` | |
| kafka-to-store | | `transactions` | `lakehouse-write` |
| yahoo-connect | | | `lakehouse-write` |
| target | | | `lakehouse-write` |
| training | | | `lakehouse-read`, `models-write` |
| inference | | | `lakehouse-read`, `predictions-write`, `models-read` |

| Lambda function | Sends to | Receives from | Capabilities |
| --- | --- | --- | --- |
| master-index | `live-filings` | | `seen-keys`, `read-secrets` |
| scraper | `live-transactions` | `live-filings` | `read-secrets` |
| kafka-to-store | `live-tickers` | `live-transactions` | `lakehouse-write` |
| yahoo-connect | | | |
| target | | | `lakehouse-write` |
| inference | | | `lakehouse-read`, `predictions-write`, `models-read`, `read-alpaca-keys` |
| close-positions | | | `read-alpaca-keys` |
| site-publisher | | | `lakehouse-read`, `models-read`, `read-alpaca-keys` |

The `site` module adds the inline policy `site` to the site-publisher role, as [site.md](site.md#publisher) describes.

Each entry grants these actions:

| Entry | Actions | Resources |
| --- | --- | --- |
| Sends to a queue | `sqs:GetQueueUrl`, `sqs:SendMessage` | That queue |
| Receives from a queue | `sqs:GetQueueUrl`, `sqs:GetQueueAttributes`, `sqs:ReceiveMessage`, `sqs:DeleteMessage` | That queue |
| `lakehouse-read` | `glue:GetDatabase`, `glue:CreateDatabase`, `glue:GetTable`, `glue:GetTables` | The Glue catalog, the database `secform4strategy` and its tables |
| | `s3:GetObject` | `warehouse/*` |
| | `s3:ListBucket` | The data bucket |
| `lakehouse-write` | The `lakehouse-read` Glue actions, plus `glue:CreateTable`, `glue:UpdateTable` | The Glue catalog, the database and its tables |
| | `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject` | `warehouse/*` |
| | `s3:ListBucket` | The data bucket |
| `predictions-write` | `glue:CreateTable`, `glue:UpdateTable` | The Glue catalog, the database and the tables `predictions_*` |
| | `s3:PutObject`, `s3:DeleteObject` | `warehouse/predictions_*` |
| `models-read` | `s3:GetObject` | `models/*` |
| | `s3:ListBucket` | The data bucket |
| `models-write` | `s3:PutObject` | `models/*` |
| `seen-keys` | `dynamodb:BatchGetItem`, `dynamodb:BatchWriteItem` | The table `secform4strategy-seen` |
| `read-secrets` | `ssm:GetParameters` | `/secform4strategy/sec-user-agent` only |
| `read-alpaca-keys` | `ssm:GetParameters` | `/secform4strategy/alpaca-api-key` and `/secform4strategy/alpaca-api-secret` |

`glue:CreateDatabase` is part of both lakehouse capabilities because the feature store creates its namespace when it is missing. The SQS trigger of a Lambda function needs `sqs:GetQueueAttributes`.

The `live` and `retrain` modules create their own roles for the services that start work:

| Role | Trusts | Permissions |
| --- | --- | --- |
| `secform4strategy-retrain` | Step Functions | Run, describe and stop the ECS tasks; pass the execution and task roles |
| `secform4strategy-retrain-scheduler` | EventBridge Scheduler | `states:StartExecution` on `retrain` |
| `secform4strategy-live-scheduler` | EventBridge Scheduler | `lambda:InvokeFunction` on the master-index and close-positions functions |
| `secform4strategy-live-score` | Step Functions | `lambda:InvokeFunction` on yahoo-connect, target and inference |
| `secform4strategy-live-tickers-pipe` | EventBridge Pipes | Receive and delete on `live-tickers`; `states:StartExecution` on `live-score` |
| `secform4strategy-site-scheduler` | EventBridge Scheduler | `lambda:InvokeFunction` on the site publisher |

The `storage` module creates the roles of the [Iceberg maintenance](#iceberg-maintenance):

| Role | Trusts | Permissions |
| --- | --- | --- |
| `secform4strategy-vacuum` | EventBridge Scheduler | `athena:StartQueryExecution` on the workgroup; Glue reads and `glue:UpdateTable` on the database; read, write and delete on `warehouse/*` and `athena-results/*` |
| `secform4strategy-compaction` | AWS Glue | Glue `GetTable` and `UpdateTable` on the database; read, write and delete on `warehouse/*`; logs in `/aws-glue/iceberg-compaction/logs` |

### Credentials in containers

No container holds a static AWS key. ECS and Lambda give the code temporary credentials for its role. boto3 finds them in its default credential chain, so the adapters create their clients with a region and no keys. AWS rotates the credentials before they expire.

## Messaging

Five queues are built. Each is an SQS standard queue with its own dead-letter queue:

| Setting | Value |
| --- | --- |
| Queues | `secform4strategy-filings`, `-transactions`, `-live-filings`, `-live-transactions`, `-live-tickers` |
| Dead-letter queues | The queue name plus `-dlq` |
| Visibility timeout | 300 seconds |
| `maxReceiveCount` | 5 |
| Retention | 4 days on the queues, 14 days on the dead-letter queues |
| Encryption | SSE with SQS-managed keys |

A received message stays hidden for the visibility timeout. If the consumer does not delete it in that time, SQS delivers it again. After 5 receives without a delete, SQS moves the message to the dead-letter queue.

The queues are the platform layer of the error contract in [error-handling.md](error-handling.md):

| Outcome of a message | ECS consumer | Lambda handler | SQS result |
| --- | --- | --- | --- |
| Done | `ack` deletes it | Not in `batchItemFailures` | Deleted |
| `RetryableError` | No ack | In `batchItemFailures` | Delivered again after 300 seconds |
| `PermanentError` | Logs it, then `ack` deletes it | Logs it, not in `batchItemFailures` | Deleted |
| Crash (a defect) | No ack | The invocation fails, so the whole batch | Delivered again; after 5 receives, moved to the dead-letter queue |
| Body is not JSON | `SqsQueue` logs it and deletes it | `sqs_messages` logs it and leaves it out | Deleted |

Every message that exhausts its SQS retries ends in a dead-letter queue, where it waits 14 days for a manual redrive. A `PermanentError` message is deleted, so it never reaches one. Each dead-letter queue has a CloudWatch alarm `secform4strategy-<queue>-dead-letters`. It goes into alarm when the dead-letter queue holds at least one message, checked every 5 minutes, and back to OK when it is empty. Both changes publish to the SNS topic `secform4strategy-queue-alerts`, which emails `alert_email`. The recipient confirms the subscription once, from the email AWS sends. A second alarm per state machine, `secform4strategy-<workflow>-failed-runs` for `retrain` and `live-score`, fires when `ExecutionsFailed` is above 0 in 5 minutes and publishes to the same topic.

## CI/CD

![AWS CI/CD](diagrams/aws-ci-cd.drawio.svg)

CI and Terraform own different things:

| Owner | Manages |
| --- | --- |
| Terraform | Every AWS resource, including the ECR repositories and the CI roles |
| CI | The images in ECR, and the runs of `terraform plan` and `terraform apply` |

Four workflows run in `.github/workflows/`:

| Workflow | Trigger | Does |
| --- | --- | --- |
| `quality.yml` | Pull requests and pushes to master | The quality gate: quality-static and type-check |
| `images.yml` | A successful `quality` run on a push to master | Builds a `linux/arm64` image for each service whose code changed, tags it with that code's last commit, and pushes it to ECR |
| `terraform.yml` | Pull requests that change `infra/` or `site/`; on master, each completed `images` run; or a manual run | `terraform fmt -check`, `terraform validate` and `terraform plan`; on master, an apply of exactly that plan after approval |

`infra/scripts/push-images.sh` builds and pushes the same tags from a developer machine; Docker must be running and the service folders must have no uncommitted changes. CI then skips those images, because the tags already exist.

A merge to master therefore runs `quality`, then `images`, and a `terraform` run with two jobs:

1. `plan` runs `terraform plan -out=tfplan` on the merged commit with the read-only plan role. The plan appears on the run's summary page. The saved plan holds sensitive values in plain text, and the artifacts of a public repository can be downloaded by any signed-in GitHub user, so the job encrypts it (AES-256 with PBKDF2, key in the repository secret `TFPLAN_KEY`) and keeps the encrypted artifact for one day. The apply job decrypts it with the same secret.
2. `apply` waits for approval in the environment `aws`, then runs `terraform apply tfplan`. It applies exactly the plan the reviewer read. If the state changed after the plan, Terraform refuses the saved plan and the run fails; run the workflow again for a fresh plan. A plan without changes skips `apply`.

Master runs queue one after another, so each plan is made after the previous apply. Terraform reads the newest image of each repository when it plans. On master the workflow starts only when `images` has finished successfully, so each plan deploys the images that run just pushed.

Each workflow pins its actions to a full commit SHA, with the release tag in a comment.

The branch rules of master require a pull request whose `quality-static` check passes. They block force pushes and deletion of master.

### OIDC trust

GitHub Actions authenticates to AWS with OIDC. A workflow requests a token from `token.actions.githubusercontent.com`, and AWS STS exchanges it for temporary credentials of one role. GitHub holds no AWS key.

Each role trusts the provider only for the audience `sts.amazonaws.com` and exact `sub` claims. `github_repository` in `infra/envs/demo/main.tf` sets the repository.

| Role | Trusted subject | Permissions |
| --- | --- | --- |
| `secform4strategy-github-images` | `repo:josemita87/SecForm4Strategy:ref:refs/heads/master` | `ecr:GetAuthorizationToken`, and image push and pull on `secform4strategy/*` |
| `secform4strategy-github-plan` | `repo:josemita87/SecForm4Strategy:pull_request`, and `repo:josemita87/SecForm4Strategy:ref:refs/heads/master` for the plan of a master run | `ReadOnlyAccess`, plus `s3:PutObject` and `s3:DeleteObject` on `*.tflock` in the state bucket, minus reads of the CloudFront key-value store and of the SSM secrets |
| `secform4strategy-github-apply` | `repo:josemita87/SecForm4Strategy:environment:aws` | `AdministratorAccess` |

The plan role can read every resource and the state, and can write only the lock file. A pull request therefore cannot change any resource. A pull request branch can assume the plan role, so the inline policy `deny-secrets` denies it three things:

- `cloudfront-keyvaluestore:GetKey` and `cloudfront-keyvaluestore:ListKeys` on all resources. The key-value store `secform4strategy-site-auth` holds the hash of the site password.
- `ssm:GetParameter`, `ssm:GetParameters` and `ssm:GetParameterHistory` on `/secform4strategy/*`, the [secrets](#secrets), and `ssm:GetParametersByPath` on all paths. Access to a path covers every parameter below it, so a recursive read of `/` returns the secrets.
- `kms:Decrypt` through SSM (`kms:ViaService` is `ssm.<region>.amazonaws.com`). The `SecureString` parameters use the key `alias/aws/ssm`.

Terraform manages no SSM parameter, so `terraform plan` reads none of them and works under these denies.

### Approval gate

Only a job that runs in the GitHub environment `aws` can assume `secform4strategy-github-apply`. The environment admits only master and requires a reviewer's approval, so GitHub holds every apply job until a reviewer approves it.

## Iceberg maintenance

Every Iceberg commit adds a snapshot, a manifest and at least one data file. The live path commits to `BI4` and `BIR4` several hundred times on a busy day. Until 2026-11-26 it also committed to `P`. On that day, after 6 days of live commits, `P` had:

| Measure | Value |
| --- | --- |
| Snapshots | 949 |
| Manifests in the current snapshot | 752 |
| Data files in the current snapshot | 772, half of them about 3 KB; 361 MB, 24.5 million rows |
| Objects under `warehouse/p_v1/` | 997 data objects (646 MB) and 2,747 metadata objects (266 MB) |
| Current metadata file | 623 KB |

`P` has no partitions and no sort order. pyiceberg reads all manifests to plan a scan, which took about 10 seconds from outside AWS.

Two mechanisms maintain the tables:

| Mechanism | Tables | What it does |
| --- | --- | --- |
| Athena `VACUUM`, started by the EventBridge Scheduler schedule `secform4strategy-vacuum-<table>` at 03:00 New York time every day | `vacuumed_tables`: every table, `predictions_v1` included | Expires snapshots older than 5 days, keeping at least 1. Deletes the data and metadata files that only expired snapshots used. Keeps the 100 newest metadata files. Deletes orphan files older than 5 days: files under the table location that no snapshot uses, for example from a failed commit. |
| Glue table optimizer `compaction`, strategy `binpack` | `compacted_tables`: `bi4_v1`, `bir4_v1`, `predictions_v1` | Starts when a table holds 500 files smaller than 75% of its `write.target-file-size-bytes`. Rewrites them into files of about that size. |

Each schedule calls the Athena API `StartQueryExecution` directly, with no Lambda function, in the workgroup `secform4strategy`. The role `secform4strategy-vacuum` gives the query its Glue and S3 permissions. A failed `VACUUM`, for example on a table that does not exist yet, fails only that query, and the next night runs it again. The schedules and the compaction run whatever the switches are. No code reads an older snapshot, so expiry removes nothing the services use. The `VACUUM` settings are the Athena defaults; the table properties `vacuum_max_snapshot_age_seconds`, `vacuum_min_snapshots_to_keep` and `vacuum_max_metadata_files_to_keep` change them.

Glue compaction runs as the role `secform4strategy-compaction`. `CreateTableOptimizer` fails for a table that does not exist, so a table joins `compacted_tables` only after its first push has created it.

### Compaction of `P`

`P` is not in `compacted_tables` yet. Compaction aims for the table's `write.target-file-size-bytes`. At the default 512 MB it would rewrite `P` into one file of about 360 MB, and the replace of a rebased ticker would then rewrite that whole file.

`IcebergFeatureStore` sets the table properties itself, before its first write to a table: `commit.retry.num-retries = 0` on every table, and the spec's `properties`. The `p` entry of `prices-feature-pipeline/yahoo_connect/src/spec.yaml` sets `write.target-file-size-bytes` to 16 MiB (16777216). No manual step is needed.

To compact `P`:

1. Let one batch yahoo-connect run write `P`, so the 16 MiB property is set.
2. Add `"p_v1"` to `compacted_tables` in `infra/envs/demo/main.tf`.
3. Run `terraform apply`.

### Commits that race

A maintenance commit and a service commit can race. An Iceberg commit is atomic, so the commit that loses changes nothing. `IcebergFeatureStore` turns a lost commit (`CommitFailedException`) and a failed concurrency check (`ValidationException`) into `RetryableError`. `with_backoff` then reloads the table and repeats the whole upsert, append or replace, at most 4 times. After that, the `live-score` step retry or the SQS redelivery runs it again. `commit.retry.num-retries = 0` turns off pyiceberg's own commit retry. That retry appends the rows of an upsert again without matching their keys, so two racing upserts of one new key would store it twice. Glue compaction fails its commit when a service has rewritten a file that the compaction also rewrote, and tries again later. Glue suspends the optimizer after 4 failed runs in a row.

### Maintenance cost

| Item | Price | Runs per month | Estimate per month |
| --- | --- | --- | --- |
| `VACUUM` | $5 per TB scanned, at least 10 MB per query | 6 tables × 30 nights = 180 | Under $0.01, plus S3 list and get requests of a few cents at most |
| Glue compaction | $0.44 per DPU-hour, billed per second, at least 1 minute per run | About 10 per table: 30 now, 40 with `P` | $0.45 to $1.30 now, $0.60 to $1.75 with `P` |
| First compaction of `P` | | Once | About $0.07 |

AWS does not publish how many DPUs an optimizer run uses. The estimate assumes 2 DPUs, as in the AWS pricing example, and 1 to 3 minutes per run, which gives $0.015 to $0.044 per run. `ListTableOptimizerRuns` reports the real DPU-hours of each run.

Other options cost more or do less:

| Option | Why not |
| --- | --- |
| Glue optimizers `retention` and `orphan_file_deletion` | Each run bills at least 1 minute of its DPUs: about $0.80 to $2.30 per month with weekly runs on 6 tables, and 7 times that with daily runs. `VACUUM` does the same work for under $0.01. |
| Athena `OPTIMIZE` for compaction | About $0.002 per run of `P`, but Athena accepts no table property for the file size it writes. `P` would become a few large files, and each replace would rewrite most of the table. |
| A pyiceberg maintenance job | pyiceberg 0.12 expires snapshots only in the metadata: it deletes no files. It has no compaction and no orphan file removal. |

## Cost

| State | Cost | What is billed |
| --- | --- | --- |
| Dormant (all switches off) | About $0 per day | S3 storage and ECR storage. The VPC, subnets, internet gateway, S3 gateway endpoint, security group, IAM, Glue database, idle SQS queues, idle Lambda functions, the DynamoDB table on demand and the state machines cost nothing. |
| Live only (`live_enabled = true`, `switched_on = false`) | Cents to a few dollars per month | No NAT gateway and no Elastic IP. Lambda invocations, Step Functions transitions, SQS and DynamoDB requests, and the site publisher. |
| Batch path switched on (`switched_on = true`) | About $1.20 per day, plus usage | The NAT gateway (about $1.08 per day) and its Elastic IP (about $0.12 per day). Usage: Fargate, NAT data processing, Athena scans. |

The [Iceberg maintenance](#maintenance-cost) adds about $0.30 to $1.30 per month in every state.

The site adds the publisher's Lambda cost while its schedule runs (`switched_on` or `live_enabled`), about $0.86 per month for each second a publish takes ([site.md](site.md#cost)).

The $10 monthly budget alerts at 50% of actual cost and at 100% of forecast cost. It covers the live path all month plus several days with the batch path switched on. November 2026 cost more than average because of the 5-year backfill: $8.52 of usage from 1 to 23 November, covered by account credits.

## Operating

### Run Terraform

CI applies master. Run Terraform locally only to read a plan.

Prerequisites:

- Terraform 1.10 or later.
- An AWS CLI profile `secform4` for account `100118195151`.
- `infra/envs/demo/terraform.tfvars` with `alert_email` set. `terraform.tfvars.example` shows the format.

Steps:

1. `cd infra/envs/demo`
2. `AWS_PROFILE=secform4 terraform init`
3. `AWS_PROFILE=secform4 terraform plan -lock=false`

The provider's `allowed_account_ids` rejects any other account. A local apply from a branch is undone by the next apply of master.

### Switches

`infra/envs/demo/switch.auto.tfvars` holds three switches. A change takes effect when it is merged to master and its apply is approved.

| Switch | Default | On master | While `true` |
| --- | --- | --- | --- |
| `switched_on` | `false` | `false` | The batch path is switched on: the NAT gateway exists, and the weekly `retrain` schedule may run. |
| `weekly_retrain_enabled` | `true` | `true` | The Saturday `retrain` schedule is enabled, but only while `switched_on` is `true`. |
| `live_enabled` | `false` | `true` | The live poll and close-positions schedules are enabled, independently of `switched_on`. |

The site publisher's schedule runs while `switched_on` or `live_enabled` is `true`. On master, the live path runs, there is no NAT gateway, and the batch path is dormant.

`make switch-on` and `make switch-off` set `switched_on` from master, which switches the batch path, commit the change and push it. They leave the other two switches as they are. The NAT gateway takes a few minutes to create and to delete.

Turn `weekly_retrain_enabled` off while a long manual run uses the batch queues. `live_enabled` must be off while a full load runs the scraper at 8 requests per second: with the live path's 4.5, the total passes SEC's 10.

### Secrets

The secrets are `SecureString` parameters in SSM Parameter Store: `/secform4strategy/sec-user-agent`, `/secform4strategy/alpaca-api-key` and `/secform4strategy/alpaca-api-secret`. Create or change them with the AWS CLI, never in Terraform, so their values never enter the Terraform state. The site password is a hash in a CloudFront key-value store, written by `scripts/set_site_password.sh` and never by Terraform ([site.md](site.md#password)).

Create or change a secret:

```bash
aws ssm put-parameter --profile secform4 --type SecureString --overwrite --name /secform4strategy/<name> --value '<value>'
```

ECS tasks read a changed value at their next start. Lambda functions read it at their next cold start.

### Monitoring

`make status` prints the state of the stack in one screen, in about 15 seconds. It only reads:

| Section | Shows |
| --- | --- |
| Header | The time in UTC, whether the NAT gateway exists, and whether each schedule is enabled |
| `retrain` | Each running run, its current step, how long that step has run, and its attempt number |
| `queues` | Per queue: messages waiting, messages deleted per second over the last 10 minutes, the ETA (waiting divided by that rate), and the dead-letter depth |
| `tasks` | Each running ECS task, its revision, whether a run or a person started it, and for how long |
| `errors` | The `ERROR` log lines of the last hour, per service, for the tasks and the Lambdas |
| `live` | The `live-score` runs of the last 24 hours by outcome, and the latest failure's error |
| `model` | The promoted model folder that `latest.json` names, and when it was written |

yahoo-connect, target and training read tables, not a queue, so they have no ETA. `make status` shows how long they have run.

The CloudWatch dashboard `secform4strategy` shows the same metrics as graphs: queue depths, messages processed per minute, the backlog ETA of `filings` and `transactions` at the rate of the last 15 minutes, dead-letter depths, `retrain` and `live-score` runs, the live Lambdas' invocations, errors and p90 duration, and `ERROR` log lines per 15 minutes. `terraform output dashboard` prints its URL. A dashboard with at most 50 metrics is free. The log widget runs a Logs Insights query, billed per GB scanned, each time the dashboard is opened.

### Start a run by hand

```bash
aws stepfunctions start-execution --profile secform4 \
  --state-machine-arn arn:aws:states:us-east-1:100118195151:stateMachine:secform4strategy-retrain \
  --name <run-name> --input '<run input>'
```

The run name must be unique among the state machine's runs. "Run input" above lists the overrides.

### Test the live path with one filing

Send one filing to `live-filings`. The message body is `{"accession": ..., "file_path": ..., "filed_at": ...}`, as master-index builds it. Then follow it:

1. Read `/aws/lambda/secform4strategy-live-scraper`. It logs `1 of 1 filings -> <n> transactions`.
2. Read `/aws/lambda/secform4strategy-live-kafka-to-store`. It logs `Upserted <n> of <n> transactions into BI4`.
3. Open the newest run of `secform4strategy-live-score` in the Step Functions console. Its input holds the tickers.

To test only `live-score`, send `{"tickers": ["<ticker>"]}` to `live-tickers`. The target service needs `RT4`, which the batch target step writes, and inference needs a model in `models/`.

## Site

The `site` module serves a password-protected study website from S3 through CloudFront. [site.md](site.md) describes it. The site also uses two resources that other modules create:

- `storage` creates the ECR repository `secform4strategy/site-publisher`.
- `iam` creates the role `secform4strategy-live-site-publisher`.

The `site` module adds these resources:

- The bucket `secform4strategy-site-<account>` and one object per site file, which Terraform uploads from `site/`.
- A CloudFront distribution with an origin access control, the cache policies `secform4strategy-site-static` and `secform4strategy-site-data`, the function `secform4strategy-site-auth` and its key-value store.
- The Lambda `secform4strategy-site-publisher`, outside the VPC, its log group, the schedule `secform4strategy-site-publish`, its role `secform4strategy-site-scheduler`, and the EventBridge rule `secform4strategy-site-live-score-finished`.

## Design decisions

| Decision | Rejected alternative | Reason |
| --- | --- | --- |
| scikit-learn model in S3, scored in a Lambda function or a task | SageMaker | The model is a small scikit-learn pipeline. A SageMaker endpoint bills every hour it is up. |
| Live path as Lambda handlers of the batch services, on the same images | A separate scorer that computes the features again | One feature implementation for training and live scoring leaves no skew between them. |
| Live path scores and trades at once | Waiting for the next market print, which the label uses | The label uses the next print because historical execution times are not available. Trading earlier keeps the speed from disclosure. |
| No provisioned concurrency | One warm instance per live function | It costs about $10 per month per function. A cold filing reaches inference about 1 to 2 minutes later. |
| Lambda secrets read by `SsmSettings` at cold start | Terraform reads them and sets them as environment variables | The values would enter the Terraform state. |
| `skip_destroy` on task definitions | Terraform deregisters replaced revisions | A running `retrain` run can no longer start tasks from a deregistered revision. |
| Fargate Spot first, On-Demand fallback | On-Demand only (`FARGATE`) | Spot (`FARGATE_SPOT`, ARM64 supported) is up to 70% cheaper. After 2 Spot retries, a `Catch` waits 600 seconds and runs the step On-Demand, so repeated interruptions cannot stall a multi-day backfill. Every step is idempotent, so a reclaimed task only repeats its batch. |
| NAT gateway only while the batch path is switched on | An always-on NAT gateway | An always-on NAT gateway costs about $32 per month, more than three times the budget. The live path runs outside the VPC and needs none. |
| S3 gateway endpoint plus NAT gateway | Interface endpoints for ECR (API and Docker), CloudWatch Logs, SQS, SSM and Glue | Six or more interface endpoints in two availability zones cost about $88 per month or more. The batch tasks need the internet for SEC EDGAR and Yahoo Finance anyway, so the NAT gateway is required. |
| OIDC roles for CI | An IAM user with access keys stored in GitHub | A stored key lives until someone rotates it, and anyone who reads it can use it. OIDC credentials are temporary and bound to one repository and one trigger. |
