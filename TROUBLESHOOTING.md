# FSx ONTAP Intelligent SSD Scaling - Troubleshooting Guide

## Common Issues and Solutions

### 1. CloudWatch Alarm in INSUFFICIENT_DATA State

**Symptoms:**
- Alarm shows `StateValue: INSUFFICIENT_DATA`
- No metrics visible in CloudWatch console
- Alarm not triggering despite high storage usage

**Causes:**
- File system recently created (metrics not yet available)
- File system recently scaled (metrics temporarily paused during administrative actions)
- File system in MISCONFIGURED state (>90% full)
- File system in UPDATING state

**Solution:**

Wait 5-10 minutes after file system returns to AVAILABLE state for metrics to resume publishing.

**Verify metrics are publishing:**
```bash
aws cloudwatch get-metric-statistics \
  --namespace AWS/FSx \
  --metric-name StorageCapacityUtilization \
  --dimensions Name=FileSystemId,Value=fs-XXXXXXXXXXXX \
  --start-time $(date -u -d '1 hour ago' +%Y-%m-%dT%H:%M:%S) \
  --end-time $(date -u +%Y-%m-%dT%H:%M:%S) \
  --period 300 \
  --statistics Average \
  --region eu-west-1
```

**Check file system state:**
```bash
aws fsx describe-file-systems \
  --file-system-ids fs-XXXXXXXXXXXX \
  --region eu-west-1 \
  --query 'FileSystems[0].[Lifecycle,StorageCapacity]'
```

**Expected:** `["AVAILABLE", 2048]`

---

### 2. IAM Permission Errors (AccessDeniedException)

**Symptoms:**
```
[DEPLOYMENT] ERROR: Failed to retrieve deployment info: An error occurred (AccessDeniedException)
when calling the DescribeFileSystems operation: User: arn:aws:sts::xxx:assumed-role/xxx is not
authorized to perform: fsx:DescribeFileSystems
```

**Causes:**
- IAM policy missing required permissions
- Deployed before 2026-02-12 (before IAM fix)
- Manual policy modifications removed permissions

**Solution:**

The CloudFormation template includes all required permissions automatically. If you deployed before 2026-02-12, update the IAM policy:

**Check current policy:**
```bash
aws iam get-role-policy \
  --role-name FSxOntapStorageScaler-Role-fsx-scaling-eu-west-1 \
  --policy-name FSxOntapStorageScalerPolicy \
  --region eu-west-1
```

**Update policy:**
```bash
cat > /tmp/updated-policy.json << 'EOF'
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "fsx:DescribeFileSystems",
        "fsx:UpdateFileSystem"
      ],
      "Resource": "*"
    },
    {
      "Effect": "Allow",
      "Action": [
        "cloudwatch:GetMetricStatistics",
        "cloudwatch:GetMetricData"
      ],
      "Resource": "*"
    },
    {
      "Effect": "Allow",
      "Action": "sns:Publish",
      "Resource": "arn:aws:sns:eu-west-1:123456789012:fsx-scaling-SNSTopic-GXNO5v6KIdOn"
    },
    {
      "Effect": "Allow",
      "Action": [
        "logs:CreateLogGroup",
        "logs:CreateLogStream",
        "logs:PutLogEvents"
      ],
      "Resource": "arn:aws:logs:eu-west-1:123456789012:*"
    }
  ]
}
EOF

aws iam put-role-policy \
  --role-name FSxOntapStorageScaler-Role-fsx-scaling-eu-west-1 \
  --policy-name FSxOntapStorageScalerPolicy \
  --policy-document file:///tmp/updated-policy.json
```

**Note:** Replace the SNS topic ARN with your actual topic ARN.

**Verify permissions:**
```bash
# Wait 5 seconds for IAM propagation
sleep 5

# Trigger test alarm
aws cloudwatch set-alarm-state \
  --alarm-name fsx-scaling-StorageCapacityAlarm \
  --state-value ALARM \
  --state-reason "Permission test" \
  --region eu-west-1

# Check logs
sleep 10
aws logs filter-log-events \
  --log-group-name "/aws/lambda/fsx-scaling" \
  --start-time $(($(date +%s) - 30))000 \
  --region eu-west-1 \
  --query 'events[*].message' \
  --output text | grep -E '\[DEPLOYMENT\]|\[HANDLER\]'
```

**Expected:** No AccessDeniedException errors, deployment info retrieved successfully.

---

### 3. Scaling Blocked by Cooldown Period

**Symptoms:**
```
[HANDLER] ✗ Cooldown period not met. Last scaling was 1.0 hours ago.
Minimum interval is 6 hours. Skipping.
```

**Causes:**
- Recent scaling operation within cooldown window
- Default cooldown period (6 hours) too long for workload
- Multiple alarm triggers in short period

**Solution:**

**Option A: Wait for cooldown to expire**
```bash
# Check time since last scaling
aws fsx describe-file-systems \
  --file-system-ids fs-XXXXXXXXXXXX \
  --region eu-west-1 \
  --query 'FileSystems[0].AdministrativeActions[?ActionType==`FILE_SYSTEM_UPDATE`] | [0].RequestTime'
```

**Option B: Adjust cooldown period**

Update CloudFormation stack with shorter cooldown:
```bash
aws cloudformation update-stack \
  --stack-name fsx-scaling \
  --use-previous-template \
  --parameters \
    ParameterKey=FileSystemId,UsePreviousValue=true \
    ParameterKey=EmailAddress,UsePreviousValue=true \
    ParameterKey=PercentIncrease,UsePreviousValue=true \
    ParameterKey=MinHoursBetweenScaling,ParameterValue=3 \
  --capabilities CAPABILITY_NAMED_IAM \
  --region eu-west-1
```

**Option C: Manual scaling (bypass cooldown)**

If urgent, scale manually:
```bash
aws fsx update-file-system \
  --file-system-id fs-XXXXXXXXXXXX \
  --storage-capacity 3072 \
  --region eu-west-1
```

---

### 4. Lambda Function Not Triggering

**Symptoms:**
- Alarm state changes to ALARM
- No Lambda execution logs
- No SNS notifications received

**Causes:**
- SNS subscription not confirmed
- Lambda function not subscribed to SNS topic
- Lambda execution role missing permissions

**Solution:**

**Check SNS subscription:**
```bash
aws sns list-subscriptions-by-topic \
  --topic-arn arn:aws:sns:eu-west-1:123456789012:fsx-scaling-SNSTopic-GXNO5v6KIdOn \
  --region eu-west-1
```

**Expected:** Subscription with `Protocol: lambda` and `SubscriptionArn` (not "PendingConfirmation")

**Manually trigger Lambda:**
```bash
aws lambda invoke \
  --function-name fsx-scaling \
  --cli-binary-format raw-in-base64-out \
  --payload '{"Records":[{"EventSource":"aws:sns","Sns":{"Subject":"ALARM: Test","Message":"{\"AlarmName\":\"test\"}"}}]}' \
  --region eu-west-1 \
  /tmp/response.json

cat /tmp/response.json
```

**Check Lambda logs:**
```bash
aws logs tail /aws/lambda/fsx-scaling --follow --region eu-west-1
```

---

### 5. Incorrect Deployment Type Detection

**Symptoms:**
```
[DEPLOYMENT] Type: SINGLE_AZ_1, HA Pairs: 1, Current Capacity: 2048 GiB
```
But file system is actually SINGLE_AZ_2.

**Causes:**
- FSx API returning unexpected deployment type value
- File system migrated between generations
- API response format changed

**Solution:**

**Verify actual deployment type:**
```bash
aws fsx describe-file-systems \
  --file-system-ids fs-XXXXXXXXXXXX \
  --region eu-west-1 \
  --query 'FileSystems[0].[OntapConfiguration.DeploymentType,OntapConfiguration.HAPairs]'
```

**Expected:** `["SINGLE_AZ_2", 1]`

**Check Lambda logs for API response:**
```bash
aws logs filter-log-events \
  --log-group-name "/aws/lambda/fsx-scaling" \
  --filter-pattern "[DEPLOYMENT]" \
  --region eu-west-1 \
  --query 'events[*].message' \
  --output text
```

If deployment type is incorrect, file a support case with AWS.

---

### 6. Growth Rate Calculation Errors

**Symptoms:**
```
[GROWTH] ERROR: Insufficient data for growth analysis. Need 7 days of metrics.
```

**Causes:**
- File system created less than 7 days ago
- Metrics not available for full 7-day period
- CloudWatch metrics retention issue

**Solution:**

**Check available metrics:**
```bash
aws cloudwatch get-metric-statistics \
  --namespace AWS/FSx \
  --metric-name StorageUsed \
  --dimensions Name=FileSystemId,Value=fs-XXXXXXXXXXXX \
  --start-time $(date -u -d '7 days ago' +%Y-%m-%dT%H:%M:%S) \
  --end-time $(date -u +%Y-%m-%dT%H:%M:%S) \
  --period 3600 \
  --statistics Average \
  --region eu-west-1 \
  --query 'Datapoints | length(@)'
```

**Expected:** At least 168 datapoints (7 days × 24 hours)

**Workaround for new file systems:**

The Lambda will use default increment (base percentage) if insufficient data. This is expected behavior for new deployments.

---

### 7. Scaling to Maximum Capacity

**Symptoms:**
```
[HANDLER] ✗ File system at or near maximum capacity (524288 GiB). Cannot scale further.
```

**Causes:**
- File system reached deployment type limit
- SINGLE_AZ_2 with 1 HA pair at 512 TiB
- MULTI_AZ_2 at 512 TiB
- First-generation at 192 TiB

**Solution:**

**Option A: Add HA pairs (SINGLE_AZ_2 only)**

SINGLE_AZ_2 supports up to 12 HA pairs (6 PiB total, 1 PiB per file system):
```bash
# This requires creating a new file system with more HA pairs
# Cannot modify existing file system HA pair count
```

**Option B: Migrate to larger deployment type**

Migrate SINGLE_AZ_1 → SINGLE_AZ_2 or MULTI_AZ_1 → MULTI_AZ_2:

- Requires creating new file system
- Use SnapMirror or backup/restore for data migration

**Option C: Archive/delete old data**

Free up space by archiving or deleting unused data:
```bash
# Connect to file system and analyze storage usage
# Use NetApp tools to identify large/old files
```

---

### 8. SNS Notification Not Received

**Symptoms:**
- Lambda executes successfully
- Logs show `[SNS] Notification sent successfully`
- No email received

**Causes:**
- Email subscription not confirmed
- Email in spam folder
- SNS topic subscription pending

**Solution:**

**Check subscription status:**
```bash
aws sns list-subscriptions-by-topic \
  --topic-arn arn:aws:sns:eu-west-1:123456789012:fsx-scaling-SNSTopic-GXNO5v6KIdOn \
  --region eu-west-1 \
  --query 'Subscriptions[?Protocol==`email`]'
```

**Expected:** `SubscriptionArn` should NOT be "PendingConfirmation"

**Resend confirmation:**
```bash
aws sns subscribe \
  --topic-arn arn:aws:sns:eu-west-1:123456789012:fsx-scaling-SNSTopic-GXNO5v6KIdOn \
  --protocol email \
  --notification-endpoint your-email@example.com \
  --region eu-west-1
```

Check email (including spam folder) for confirmation link.

---

### 9. Lambda Timeout Errors

**Symptoms:**
```
Task timed out after 30.00 seconds
```

**Causes:**
- CloudWatch API calls taking too long
- Network connectivity issues
- FSx API throttling

**Solution:**

**Increase Lambda timeout:**
```bash
aws lambda update-function-configuration \
  --function-name fsx-scaling \
  --timeout 60 \
  --region eu-west-1
```

**Check for API throttling:**
```bash
aws logs filter-log-events \
  --log-group-name "/aws/lambda/fsx-scaling" \
  --filter-pattern "ThrottlingException" \
  --region eu-west-1
```

If throttling occurs, add exponential backoff to API calls.

---

### 10. Extreme Growth False Positives

**Symptoms:**
```
[GROWTH] Growth rate: 25.50% per day (extreme)
[INCREMENT] Final result: 100% increase → 4096 GiB
```
But actual growth is normal.

**Causes:**
- Data migration or bulk upload skewing metrics
- Compression/deduplication changes
- Temporary spike in storage usage

**Solution:**

**Option A: Disable intelligent scaling temporarily**
```bash
aws cloudformation update-stack \
  --stack-name fsx-scaling \
  --use-previous-template \
  --parameters \
    ParameterKey=FileSystemId,UsePreviousValue=true \
    ParameterKey=EmailAddress,UsePreviousValue=true \
    ParameterKey=PercentIncrease,UsePreviousValue=true \
    ParameterKey=MinHoursBetweenScaling,UsePreviousValue=true \
    ParameterKey=EnableIntelligentScaling,ParameterValue=false \
  --capabilities CAPABILITY_NAMED_IAM \
  --region eu-west-1
```

**Option B: Increase extreme growth threshold**

Modify Lambda code to require >30%/day for extreme category:
```python
# In calculate_growth_rate() function
if daily_growth_rate > 30:  # Changed from 20
    category = 'extreme'
```

**Option C: Wait for metrics to stabilize**

After bulk upload completes, growth rate will normalize over 7-day window.

---

## Diagnostic Commands

### Full System Health Check
```bash
#!/bin/bash
REGION="eu-west-1"
FS_ID="fs-XXXXXXXXXXXX"
STACK_NAME="fsx-scaling"

echo "=== File System Status ==="
aws fsx describe-file-systems \
  --file-system-ids $FS_ID \
  --region $REGION \
  --query 'FileSystems[0].[Lifecycle,StorageCapacity,OntapConfiguration.DeploymentType]'

echo -e "\n=== CloudWatch Alarm Status ==="
aws cloudwatch describe-alarms \
  --alarm-names ${STACK_NAME}-StorageCapacityAlarm \
  --region $REGION \
  --query 'MetricAlarms[0].[StateValue,StateReason]'

echo -e "\n=== Lambda Function Status ==="
aws lambda get-function \
  --function-name ${STACK_NAME} \
  --region $REGION \
  --query '[Configuration.LastModified,Configuration.State]'

echo -e "\n=== Recent Lambda Executions ==="
aws logs filter-log-events \
  --log-group-name "/aws/lambda/${STACK_NAME}" \
  --start-time $(($(date +%s) - 3600))000 \
  --region $REGION \
  --query 'events[*].message' \
  --output text | grep -E '\[HANDLER\]' | tail -20

echo -e "\n=== SNS Subscriptions ==="
TOPIC_ARN=$(aws cloudformation describe-stacks \
  --stack-name $STACK_NAME \
  --region $REGION \
  --query 'Stacks[0].Outputs[?OutputKey==`SNSTopicArn`].OutputValue' \
  --output text)
aws sns list-subscriptions-by-topic \
  --topic-arn $TOPIC_ARN \
  --region $REGION \
  --query 'Subscriptions[*].[Protocol,Endpoint,SubscriptionArn]'

echo -e "\n=== Recent Scaling Actions ==="
aws fsx describe-file-systems \
  --file-system-ids $FS_ID \
  --region $REGION \
  --query 'FileSystems[0].AdministrativeActions[?ActionType==`FILE_SYSTEM_UPDATE`] | [0:3].[RequestTime,Status,TargetFileSystemValues.StorageCapacity]'
```

### Enable Debug Logging

Add more verbose logging to Lambda:
```python
import json

# At start of lambda_handler
print(f"[DEBUG] Full event: {json.dumps(event, indent=2)}")
print(f"[DEBUG] Environment variables: {dict(os.environ)}")
```

---

## Getting Help

### Before Opening Support Case

1. Run full system health check (see above)
2. Collect Lambda logs for last 24 hours
3. Check CloudWatch metrics availability
4. Verify IAM permissions
5. Review recent administrative actions

### Information to Include

- Stack name and region
- File system ID
- Lambda function logs (last 24 hours)
- CloudWatch alarm configuration
- Recent scaling history
- Error messages (full text)

### AWS Support Resources

- **FSx Documentation:** https://docs.aws.amazon.com/fsx/latest/ONTAPGuide/
- **CloudWatch Alarms:** https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/AlarmThatSendsEmail.html
- **Lambda Troubleshooting:** https://docs.aws.amazon.com/lambda/latest/dg/lambda-troubleshooting.html

---

**Last Updated:** 2026-02-13
