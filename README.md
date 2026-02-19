# FSx ONTAP Intelligent SSD Scaling

Automated, intelligent storage scaling for Amazon FSx for NetApp ONTAP file systems. Scales SSD capacity based on growth velocity with automatic cooldown retry via EventBridge Scheduler.

## Features

- **Multi-generation file system support** — SINGLE_AZ_1, MULTI_AZ_1, SINGLE_AZ_2, MULTI_AZ_2
- **Dynamic capacity limits** — up to 1 PiB for SINGLE_AZ_2 based on HA pairs
- **Growth rate analysis** — 7-day historical trends drive scaling decisions
- **Intelligent increment calculation** — 0.8x to 5.0x multipliers based on growth velocity
- **Cooldown retry** — automatically retries scaling blocked by cooldown via EventBridge Scheduler
- **Scaling history tracking** — cooldown enforcement (default: 6 hours)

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

## Files

| File | Purpose |
|------|---------|
| `lambda_function.py` | Lambda function with intelligent scaling and retry logic |
| `FSxOntapDynamicStorageScaling.yaml` | CloudFormation template |
| `test_scaling_logic.py` | Unit tests for scaling logic (17 tests) |
| `test_retry_logic.py` | Unit tests for retry logic (15 tests) |
| `scaling_simulator.ipynb` | Interactive Jupyter notebook for scaling simulation |
| `deploy.sh` | Deployment script |

## Growth Rate Intelligence

Analyzes 7 days of `StorageUsed` metrics to calculate growth velocity with **acceleration detection**:

### How It Works

1. **7-day average:** Calculates growth rate over the full 168-hour window (smooth, stable workloads)
2. **24-hour recent:** Calculates growth rate over the last 24 hours (detects spikes)
3. **Uses the higher rate** to catch sudden acceleration (data migrations, bulk uploads)

This prevents underestimating growth when activity starts mid-window. For example:
- Days 0-6: 100 GiB (minimal activity)
- Day 7: 1100 GiB (1000 GiB added)
- 7-day average: 142 GiB/day (12.9%/day) → Rapid (1.5x)
- 24h rate: 1000 GiB/day (90%/day) → **Extreme (5.0x)** ✓ Used

### Growth Categories

| Growth Category | Rate | Multiplier | Example (20% base) |
|----------------|------|------------|---------------------|
| Extreme | >20%/day | 5.0x | 100% increment |
| Rapid | 10-20%/day | 1.5x | 30% increment |
| Moderate | 5-10%/day | 1.2x | 24% increment |
| Normal | 1-5%/day | 1.0x | 20% increment |
| Slow | <1%/day | 0.8x | 16% increment |

## Capacity Limits

| Deployment Type | Maximum Capacity |
|----------------|-----------------|
| SINGLE_AZ_1 | 192 TiB |
| MULTI_AZ_1 | 192 TiB |
| MULTI_AZ_2 | 512 TiB |
| SINGLE_AZ_2 | Up to 1 PiB (512 TiB × HA pairs) |

## Cooldown Retry

When a scaling request is blocked by the cooldown period (default 6 hours), the Lambda automatically:

1. Creates an EventBridge Scheduler one-time schedule
2. Schedules retry for cooldown expiry + 5 minute buffer
3. On retry, validates the operation is still needed
4. Aborts if a newer scaling operation has occurred
5. Supports up to 12 retry attempts

## Configuration

### CloudFormation Parameters

| Parameter | Default | Description |
|-----------|---------|-------------|
| `FileSystemId` | Required | FSx file system ID |
| `EmailAddress` | Required | SNS notification email |
| `LowFreeDataStorageCapacityThreshold` | 80 | Alarm threshold (%) |
| `PercentIncrease` | 20 | Base scaling increment (10-100%) |
| `MinHoursBetweenScaling` | 6 | Cooldown period (hours) |
| `EnableIntelligentScaling` | true | Enable growth-based scaling |
| `MaxIncrementPercent` | 100 | Maximum scaling increment cap (10-500%) |
| `GrowthThresholds` | (defaults) | Custom growth thresholds (JSON array) |
| `MaxRetryAttempts` | 12 | Maximum cooldown retry attempts |
| `RetryDelayMinutes` | 5 | Delay between consecutive retries |
| `RetryBufferMinutes` | 5 | Buffer after cooldown expires |
| `ScheduleCleanupAgeDays` | 7 | Delete old schedules after N days |

### Custom Growth Thresholds

The `GrowthThresholds` parameter allows customizing the growth rate categories. Format:

```json
[[20, 5.0, "extreme"], [10, 1.5, "rapid"], [5, 1.2, "moderate"], [1, 1.0, "normal"], [0, 0.8, "slow"]]
```

Each entry: `[threshold_percent, multiplier, label]`. The system checks thresholds in order and uses the first match where `growth_rate > threshold`.

**Default thresholds:**
- >20%/day → 5.0x (extreme)
- 10-20%/day → 1.5x (rapid)
- 5-10%/day → 1.2x (moderate)
- 1-5%/day → 1.0x (normal)
- <1%/day → 0.8x (slow)

Leave empty to use defaults.

## Deployment

### Quick Deploy
```bash
./deploy.sh <file-system-id> <email> <your-s3-bucket> [region] [stack-name]

# Example
./deploy.sh fs-0123456789abcdef0 ops@example.com my-lambda-artifacts eu-west-1 fsx-scaling
```

The script packages the Lambda, uploads it to your S3 bucket, and deploys the CloudFormation stack.

### Manual Deploy
```bash
# Package
zip lambda_package.zip lambda_function.py

# Upload to your S3 bucket
aws s3 cp lambda_package.zip s3://YOUR-BUCKET/fsx/DynamicScaling/lambda_function.zip

# Deploy stack (all parameters)
aws cloudformation create-stack \
  --stack-name fsx-scaling \
  --template-body file://FSxOntapDynamicStorageScaling.yaml \
  --parameters \
    ParameterKey=LambdaS3Bucket,ParameterValue=YOUR-BUCKET \
    ParameterKey=FileSystemId,ParameterValue=fs-XXXXXXXXXXXX \
    ParameterKey=EmailAddress,ParameterValue=ops@example.com \
    ParameterKey=LowFreeDataStorageCapacityThreshold,ParameterValue=80 \
    ParameterKey=PercentIncrease,ParameterValue=20 \
    ParameterKey=MinHoursBetweenScaling,ParameterValue=6 \
    ParameterKey=EnableIntelligentScaling,ParameterValue=true \
    ParameterKey=MaxIncrementPercent,ParameterValue=100 \
    ParameterKey=GrowthThresholds,ParameterValue="" \
    ParameterKey=MaxRetryAttempts,ParameterValue=12 \
    ParameterKey=RetryDelayMinutes,ParameterValue=5 \
    ParameterKey=RetryBufferMinutes,ParameterValue=5 \
    ParameterKey=ScheduleCleanupAgeDays,ParameterValue=7 \
  --capabilities CAPABILITY_NAMED_IAM \
  --region eu-west-1
```

Only `LambdaS3Bucket`, `FileSystemId`, `EmailAddress`, and `LowFreeDataStorageCapacityThreshold` are required. The rest have defaults.

### S3 Bucket Permissions

The S3 bucket used for the Lambda deployment package requires:

- **Deployer:** `s3:PutObject` — to upload the zip file
- **Lambda service:** `s3:GetObject` — to read the zip when creating the function

Same-account buckets work without extra configuration. If your bucket has a restrictive policy, add:

```json
{
  "Effect": "Allow",
  "Principal": {"Service": "lambda.amazonaws.com"},
  "Action": "s3:GetObject",
  "Resource": "arn:aws:s3:::YOUR-BUCKET/fsx/DynamicScaling/*"
}
```

## Testing

```bash
# Run scaling logic tests
python3 test_scaling_logic.py

# Run retry logic tests (requires boto3)
python3 test_retry_logic.py
```

## Monitoring

```bash
# Lambda logs
aws logs tail /aws/lambda/fsx-scaling --follow

# List retry schedules
aws scheduler list-schedules --name-prefix fsx-retry-

# Check alarm state
aws cloudwatch describe-alarms --alarm-names "Low free storage capacity alarm - fs-XXXXXXXXXXXX"
```

## Troubleshooting

See [TROUBLESHOOTING.md](./TROUBLESHOOTING.md) for common issues and solutions.

## License

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
