# AGENTS.md - AI Assistant Guide

> Context for AI coding assistants working with the FSx ONTAP Intelligent SSD Scaling codebase.

## Project Overview

**Name:** FSx ONTAP Intelligent SSD Scaling
**Type:** AWS Lambda-based Infrastructure Automation
**Language:** Python 3.12 | **Runtime:** AWS Lambda | **IaC:** CloudFormation
**AWS Services:** FSx ONTAP, CloudWatch, SNS, EventBridge Scheduler, IAM, KMS

## Directory Structure

```
fsx/
├── lambda_function.py                  # Lambda function (760 lines)
├── FSxOntapDynamicStorageScaling.yaml  # CloudFormation template
├── test_scaling_logic.py               # Scaling tests (17 tests)
├── test_retry_logic.py                 # Retry tests (15 tests)
├── scaling_simulator.ipynb             # Interactive scaling simulator
├── deploy.sh                           # Deployment script
├── README.md                           # User documentation
├── TROUBLESHOOTING.md                  # Troubleshooting guide
├── QUICKREF.md                         # Quick reference
└── AGENTS.md                           # This file
```

## Architecture

```
CloudWatch Alarm → SNS AlarmTopic → Lambda → FSx UpdateFileSystem
                                           ↓ (if cooldown blocked)
                                    EventBridge Scheduler
                                           ↓ (after cooldown expires)
                                         Lambda → FSx UpdateFileSystem
                                           ↓
                                    SNS NotificationTopic → Email
```

Two IAM roles: Lambda execution role (FSx, CW, SNS, Scheduler, PassRole) and EventBridge Scheduler role (Lambda invoke only).

Two SNS topics: AlarmTopic (CloudWatch → Lambda) and NotificationTopic (Lambda → email).

## Code Organization — lambda_function.py

```python
# Lines 1-28: Configuration and AWS clients
fileSystemId, percentIncrease, snsTopicArn, minHoursBetweenScaling,
enableIntelligentScaling, maxIncrementPercent, GROWTH_THRESHOLDS,
schedulerRoleArn, maxRetryAttempts, retryDelayMinutes, 
retryBufferMinutes, scheduleCleanupAgeDays

fsx_client, cloudwatch_client, sns, scheduler_client

# Lines 30-40: Notification
snsNotify(message)

# Lines 47-288: Retry logic
get_event_source(event) → (source_type, context)
validate_retry_context(ctx) → (is_valid, reason)
is_same_scaling_operation(ctx, history) → bool
has_in_progress_scaling(history) → bool
should_retry_again(attempt, max) → (should_retry, next_attempt)
build_retry_context(...) → dict
schedule_retry(...) → bool
cleanup_old_schedules(fs_id, days) → int

# Lines 291-489: Scaling logic
get_recent_scaling_history() → dict | None
get_deployment_info() → dict
calculate_max_capacity(type, pairs) → int (GiB)
get_cloudwatch_metrics(name, stat, hrs) → list[float]
calculate_growth_rate(history) → dict | None
calculate_intelligent_increment(capacity, growth, max) → dict

# Lines 491-746: Handler
lambda_handler(event, context)  # 7-step flow
```

## Key Design Patterns

1. **Event source detection:** `get_event_source()` returns `'sns'`, `'scheduler'`, or `'unknown'`. Lambda triggered by dedicated alarm topic (no subject filtering needed).
2. **Separate SNS topics:** AlarmTopic (CloudWatch → Lambda) and NotificationTopic (Lambda → email). Eliminates self-trigger loop.
3. **Acceleration detection:** Compares 7-day average vs 24h recent growth rate, uses the higher value to catch sudden spikes.
4. **Retry context:** Full scaling context serialized as JSON in EventBridge schedule payload. Compared against current state on retry to detect intervening operations.
5. **Cooldown enforcement:** Compares `RequestTime` of most recent `FILE_SYSTEM_UPDATE` AdministrativeAction against `minHoursBetweenScaling`.

## Testing

```bash
python3 test_scaling_logic.py    # 17 tests — scaling logic
python3 test_retry_logic.py      # 15 tests — retry logic (requires boto3)
```

Tests use `unittest` with `unittest.mock`. All AWS clients are mocked via `@patch('lambda_function.fsx_client')` etc.

### Test Classes

**test_scaling_logic.py:** TestScalingHistory, TestGrowthRateCalculation, TestIntelligentIncrement, TestDeploymentDetection, TestMaxCapacityCalculation, TestScalingLimits, TestEventHandling

**test_retry_logic.py:** TestEventSourceDetection, TestRetryContextValidation, TestScalingOperationComparison, TestInProgressDetection, TestRetryDecisionLogic

## Deployment

```bash
# Package and deploy Lambda
zip lambda_package.zip lambda_function.py
aws lambda update-function-code --function-name fsx-scaling \
  --zip-file fileb://lambda_package.zip --region eu-west-1

# Update CloudFormation stack
aws cloudformation update-stack --stack-name fsx-scaling \
  --template-body file://FSxOntapDynamicStorageScaling.yaml \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameters ParameterKey=FileSystemId,UsePreviousValue=true \
               ParameterKey=EmailAddress,UsePreviousValue=true \
               ParameterKey=LowFreeDataStorageCapacityThreshold,UsePreviousValue=true

# IMPORTANT: CF stack updates overwrite Lambda code from S3.
# Always re-deploy Lambda code AFTER stack updates.
```

## Log Tags

All print statements use tagged prefixes for filtering:

`[HANDLER]` `[DEPLOYMENT]` `[GROWTH]` `[INCREMENT]` `[HISTORY]` `[METRICS]` `[SNS]` `[RETRY]` `[SCHEDULE]` `[CLEANUP]` `[MAX_CAPACITY]`

## AI Assistant Instructions

1. **Always run tests after changes** — `python3 test_scaling_logic.py && python3 test_retry_logic.py`
2. **Maintain function signatures** — don't change parameters without updating all callers
3. **Follow error handling pattern** — try/except → print tagged error → snsNotify → raise or return
4. **Use logging tags** — every print statement must use a `[TAG]` prefix
5. **Add tests first** when adding features
6. **Keep backward compatibility** — provide defaults for new environment variables
7. **Mock pattern** — `@patch('lambda_function.fsx_client')` not `@patch('boto3.client')`

## Known Issues

None.

## Detailed Documentation

See `.agents/summary/` for in-depth documentation:

- `architecture.md` — System architecture with Mermaid diagrams
- `components.md` — All functions, parameters, and return types
- `interfaces.md` — AWS API calls and event schemas
- `data_models.md` — Data structures with field types
- `workflows.md` — Flow diagrams for all scenarios
- `dependencies.md` — Runtime and infrastructure dependencies

## License

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
