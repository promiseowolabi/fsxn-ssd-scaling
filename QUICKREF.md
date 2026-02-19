# FSx ONTAP Intelligent SSD Scaling - Quick Reference

## Growth Categories

| Category | Threshold | Multiplier | Example Increment |
|----------|-----------|------------|-------------------|
| Extreme | >20%/day | 5.0x | 100% (20% × 5.0) |
| Rapid | 10-20%/day | 1.5x | 30% (20% × 1.5) |
| Moderate | 5-10%/day | 1.2x | 24% (20% × 1.2) |
| Normal | 1-5%/day | 1.0x | 20% (20% × 1.0) |
| Slow | <1%/day | 0.8x | 16% (20% × 0.8) |

## Capacity Limits

| Deployment Type | Max Capacity | Notes |
|----------------|--------------|-------|
| SINGLE_AZ_1 | 192 TiB | First-generation |
| MULTI_AZ_1 | 192 TiB | First-generation |
| MULTI_AZ_2 | 512 TiB | Second-generation |
| SINGLE_AZ_2 | Up to 1 PiB | 512 TiB × HA pairs |

## Configuration Parameters

| Parameter | Default | Range | Description |
|-----------|---------|-------|-------------|
| `percentIncrease` | 20 | 10-100 | Base scaling increment |
| `minHoursBetweenScaling` | 6 | 1-24 | Cooldown period |
| `enableIntelligentScaling` | true | true/false | Enable intelligent logic |
| `maxIncrementPercent` | 100 | 10-500 | Maximum scaling increment cap |
| `growthThresholds` | (defaults) | JSON | Custom growth thresholds |
| `maxRetryAttempts` | 12 | 1-50 | Max cooldown retry attempts |
| `retryDelayMinutes` | 5 | 1-60 | Delay between retries |
| `retryBufferMinutes` | 5 | 1-30 | Buffer after cooldown expires |
| `scheduleCleanupAgeDays` | 7 | 1-30 | Cleanup threshold for old schedules |

## Quick Commands

### Run Tests
```bash
python3 test_scaling_logic.py
python3 test_retry_logic.py
```

### Package and Deploy Lambda
```bash
zip -q lambda_package.zip lambda_function.py
aws lambda update-function-code \
  --function-name fsx-scaling \
  --zip-file fileb://lambda_package.zip \
  --region eu-west-1
```

### Trigger Test Alarm
```bash
aws cloudwatch set-alarm-state \
  --alarm-name "Low free storage capacity alarm - fs-XXXXXXXXXXXX" \
  --state-value ALARM \
  --state-reason "Manual test" \
  --region eu-west-1
```

### Check Lambda Logs
```bash
aws logs tail /aws/lambda/fsx-scaling --follow --region eu-west-1
```

### List Retry Schedules
```bash
aws scheduler list-schedules --name-prefix fsx-retry- --region eu-west-1
```

### Deploy Stack
```bash
aws cloudformation create-stack \
  --stack-name fsx-scaling \
  --template-body file://FSxOntapDynamicStorageScaling.yaml \
  --parameters \
    ParameterKey=FileSystemId,ParameterValue=fs-XXXXXXXXXXXX \
    ParameterKey=EmailAddress,ParameterValue=ops@example.com \
  --capabilities CAPABILITY_NAMED_IAM
```

## File Reference

| File | Purpose |
|------|---------|
| `lambda_function.py` | Lambda function |
| `FSxOntapDynamicStorageScaling.yaml` | CloudFormation template |
| `test_scaling_logic.py` | Scaling logic tests (17 tests) |
| `test_retry_logic.py` | Retry logic tests (15 tests) |
| `service-2.json` | FSx API service definition (reference) |

## Log Tags

| Tag | Purpose |
|-----|---------|
| `[HANDLER]` | Main handler flow |
| `[DEPLOYMENT]` | Deployment type detection |
| `[GROWTH]` | Growth rate analysis |
| `[INCREMENT]` | Scaling increment calculation |
| `[HISTORY]` | Scaling history / cooldown |
| `[RETRY]` | Retry logic |
| `[SCHEDULE]` | EventBridge schedule creation |
| `[CLEANUP]` | Old schedule cleanup |
| `[SNS]` | Notifications |
| `[METRICS]` | CloudWatch metrics |
