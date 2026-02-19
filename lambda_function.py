# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
#
# Permission is hereby granted, free of charge, to any person obtaining a copy of
# this software and associated documentation files (the "Software"), to deal in
# the Software without restriction, including without limitation the rights to
# use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of
# the Software, and to permit persons to whom the Software is furnished to do so.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS
# FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
# COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER
# IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN
# CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

import os
import json
import boto3
import math
from datetime import datetime, timedelta, timezone

fileSystemId = os.environ.get("fileSystemId")
percentIncrease = os.environ.get("percentIncrease", "20")
snsTopicArn = os.environ.get("snsTopicArn", "")
minHoursBetweenScaling = int(os.environ.get("minHoursBetweenScaling", "6"))
enableIntelligentScaling = os.environ.get("enableIntelligentScaling", "true").lower() == "true"
maxIncrementPercent = int(os.environ.get("maxIncrementPercent", "100"))

# Growth thresholds configuration (data-driven)
DEFAULT_GROWTH_THRESHOLDS = [
    (20, 5.0, "extreme growth (>20%/day)"),
    (10, 1.5, "rapid growth (10-20%/day)"),
    (5, 1.2, "moderate growth (5-10%/day)"),
    (1, 1.0, "normal growth (1-5%/day)"),
    (0, 0.8, "slow growth (<1%/day)")
]

try:
    growth_thresholds_json = os.environ.get("growthThresholds", "")
    if growth_thresholds_json:
        GROWTH_THRESHOLDS = json.loads(growth_thresholds_json)
        print(f"[CONFIG] Using custom growth thresholds: {GROWTH_THRESHOLDS}")
    else:
        GROWTH_THRESHOLDS = DEFAULT_GROWTH_THRESHOLDS
except (json.JSONDecodeError, ValueError) as e:
    print(f"[CONFIG] Error parsing growthThresholds, using defaults: {e}")
    GROWTH_THRESHOLDS = DEFAULT_GROWTH_THRESHOLDS

# NEW: Retry configuration
schedulerRoleArn = os.environ.get("schedulerRoleArn")
maxRetryAttempts = int(os.environ.get("maxRetryAttempts", "12"))
retryDelayMinutes = int(os.environ.get("retryDelayMinutes", "5"))
retryBufferMinutes = int(os.environ.get("retryBufferMinutes", "5"))
scheduleCleanupAgeDays = int(os.environ.get("scheduleCleanupAgeDays", "7"))


fsx_client = boto3.client('fsx')
cloudwatch_client = boto3.client('cloudwatch')
sns = boto3.resource('sns')
scheduler_client = boto3.client('scheduler')  # NEW: EventBridge Scheduler client

def snsNotify(message):
    """Send SNS notification"""
    print(f"[SNS] Sending notification to topic: {snsTopicArn}")
    print(f"[SNS] Message: {message[:200]}...")  # First 200 chars
    topic = sns.Topic(snsTopicArn)  # type: ignore[union-attr]
    subject = f"Dynamic Storage Scaling event - Amazon FSx for NetApp ONTAP: {fileSystemId}"
    try:
        response = topic.publish(Subject=subject, Message=message)
        print(f"[SNS] Notification sent successfully. MessageId: {response.get('MessageId')}")
    except Exception as e:
        print(f"[SNS] ERROR: Failed to send notification. Error: {e}")


# ============================================================================
# RETRY LOGIC FUNCTIONS
# ============================================================================

def get_event_source(event):
    """
    Determine if event is from SNS alarm or EventBridge Scheduler.
    
    Returns:
        tuple: (source_type, context)
            source_type: 'sns' | 'scheduler' | 'unknown'
            context: Extracted event context
    """
    try:
        # Check for SNS event
        if 'Records' in event and len(event['Records']) > 0:
            if event['Records'][0].get('EventSource') == 'aws:sns':
                return 'sns', event
        
        # Check for EventBridge Scheduler event
        if 'source' in event and event['source'] == 'eventbridge.scheduler':
            return 'scheduler', event.get('retry_context', {})
        
        # Unknown event type
        return 'unknown', event
    except (KeyError, IndexError) as e:
        print(f"[HANDLER] Error detecting event source: {e}")
        return 'unknown', event


def validate_retry_context(retry_context):
    """
    Validate retry context is complete and not stale.
    
    Returns:
        tuple: (is_valid, reason)
    """
    # Check required fields
    required_fields = ['file_system_id', 'attempt_number', 'original_scaling_request_time']
    for field in required_fields:
        if field not in retry_context:
            return False, f"Missing required field: {field}"
    
    # Check attempt number
    attempt_number = retry_context['attempt_number']
    if attempt_number > maxRetryAttempts:
        return False, f"Attempt number {attempt_number} exceeds maximum {maxRetryAttempts}"
    
    # Check file system ID matches
    if retry_context['file_system_id'] != fileSystemId:
        return False, f"File system ID mismatch: {retry_context['file_system_id']} != {fileSystemId}"
    
    # Check context age (not too old)
    try:
        original_time = datetime.fromisoformat(retry_context.get('original_trigger_time', ''))
        age_hours = (datetime.now(timezone.utc) - original_time).total_seconds() / 3600
        if age_hours > 24:
            return False, f"Context too old: {age_hours:.1f} hours"
    except (KeyError, ValueError):
        pass  # original_trigger_time is optional
    
    return True, "Valid"


def is_same_scaling_operation(retry_context, current_history):
    """
    Check if current scaling operation matches original.
    
    Returns:
        bool: True if same operation (proceed), False if different (abort)
    """
    if not current_history:
        # No current history - original operation may have been cleaned up
        # Safe to proceed (cooldown has definitely passed)
        print("[RETRY] No current scaling history found. Proceeding.")
        return True
    
    try:
        original_request_time = retry_context['original_scaling_request_time']
        current_request_time = current_history['last_scale_time'].isoformat()
        
        if original_request_time == current_request_time:
            print(f"[RETRY] ✓ Same scaling operation (RequestTime: {original_request_time})")
            return True
        else:
            print(f"[RETRY] ✗ Different scaling operation detected")
            print(f"[RETRY]   Original: {original_request_time}")
            print(f"[RETRY]   Current:  {current_request_time}")
            return False
    except (KeyError, AttributeError) as e:
        print(f"[RETRY] ✗ Error comparing scaling operations: {e}")
        return False  # Conservative: abort on error


def has_in_progress_scaling(scaling_history):
    """
    Check if scaling operation is currently in progress.
    
    Returns:
        bool: True if PENDING or IN_PROGRESS, False otherwise
    """
    if not scaling_history:
        return False
    
    status = scaling_history.get('status')
    if status in ['PENDING', 'IN_PROGRESS']:
        print(f"[RETRY] ✗ Scaling operation in progress (Status: {status})")
        return True
    
    return False


def should_retry_again(attempt_number, max_attempts=None):
    """
    Determine if another retry should be scheduled.
    
    Returns:
        tuple: (should_retry, next_attempt_number)
    """
    if max_attempts is None:
        max_attempts = maxRetryAttempts
    
    if attempt_number >= max_attempts:
        return False, attempt_number
    return True, attempt_number + 1


def build_retry_context(attempt_number, last_scale_time, subject, alarm_reason, 
                       current_capacity, deployment_info, growth_analysis):
    """
    Build retry context with all necessary information.
    
    Returns:
        dict: Retry context for scheduled invocation
    """
    return {
        'file_system_id': fileSystemId,
        'attempt_number': attempt_number,
        'original_trigger_time': datetime.now(timezone.utc).isoformat(),
        'original_scaling_request_time': last_scale_time.isoformat() if isinstance(last_scale_time, datetime) else str(last_scale_time),
        'original_alarm_subject': subject,
        'original_alarm_reason': alarm_reason,
        'original_storage_metrics': {
            'current_capacity': current_capacity
        },
        'growth_analysis': growth_analysis if growth_analysis else {},
        'deployment_info': deployment_info
    }


def cleanup_old_schedules(file_system_id, age_days):
    """
    Delete schedules older than age_days for the file system.
    
    Returns:
        int: Number of schedules deleted
    """
    try:
        cutoff_time = datetime.now(timezone.utc) - timedelta(days=age_days)
        
        print(f"[CLEANUP] Checking for schedules older than {age_days} days")
        
        # List schedules for this file system
        response = scheduler_client.list_schedules(
            NamePrefix=f'fsx-retry-{file_system_id}-cooldown-',
            MaxResults=100
        )
        
        schedules = response.get('Schedules', [])
        print(f"[CLEANUP] Found {len(schedules)} schedules")
        
        deleted_count = 0
        for schedule in schedules:
            creation_date = schedule['CreationDate']
            
            if creation_date < cutoff_time:
                try:
                    scheduler_client.delete_schedule(Name=schedule['Name'])
                    print(f"[CLEANUP] ✓ Deleted old schedule: {schedule['Name']}")
                    deleted_count += 1
                except Exception as e:
                    error_code = getattr(e, 'response', {}).get('Error', {}).get('Code', str(e))
                    if 'ResourceNotFound' in str(error_code):
                        print(f"[CLEANUP] Schedule already deleted: {schedule['Name']}")
                    else:
                        print(f"[CLEANUP] Failed to delete {schedule['Name']}: {error_code}")
        
        print(f"[CLEANUP] Deleted {deleted_count} old schedules")
        return deleted_count
        
    except Exception as e:
        print(f"[CLEANUP] Error during cleanup: {e}")
        return 0


def schedule_retry(last_scale_time, retry_context, attempt_number, lambda_arn):
    """
    Create EventBridge schedule for retry after cooldown expires.
    
    Returns:
        bool: True if schedule created successfully, False otherwise
    """
    try:
        # Calculate retry time
        if attempt_number == 1:
            # First retry - wait for cooldown + buffer
            retry_time = last_scale_time + timedelta(hours=minHoursBetweenScaling, minutes=retryBufferMinutes)
        else:
            # Consecutive retry - use short delay
            retry_time = datetime.now(timezone.utc) + timedelta(minutes=retryDelayMinutes)
        
        retry_time_str = retry_time.strftime('%Y-%m-%dT%H:%M:%S')
        
        # Generate unique schedule name
        timestamp = int(datetime.now().timestamp())
        schedule_name = f'fsx-retry-{fileSystemId}-cooldown-{timestamp}'
        
        print(f"[SCHEDULE] Creating schedule: {schedule_name}")
        print(f"[SCHEDULE] Retry time: {retry_time_str} UTC")
        print(f"[SCHEDULE] Attempt number: {attempt_number}")
        
        # Create schedule
        scheduler_client.create_schedule(
            Name=schedule_name,
            ScheduleExpression=f'at({retry_time_str})',
            ScheduleExpressionTimezone='UTC',
            FlexibleTimeWindow={'Mode': 'OFF'},
            Target={
                'Arn': lambda_arn,
                'RoleArn': schedulerRoleArn,
                'Input': json.dumps({
                    'source': 'eventbridge.scheduler',
                    'retry_context': retry_context
                })
            }
        )
        
        print(f"[SCHEDULE] ✓ Schedule created successfully")
        return True
        
    except Exception as e:
        error_code = getattr(e, 'response', {}).get('Error', {}).get('Code', str(e))
        print(f"[SCHEDULE] ✗ Failed to create schedule: {error_code}")
        error_msg = getattr(e, 'response', {}).get('Error', {}).get('Message', '')
        if error_msg:
            print(f"[SCHEDULE] Error message: {error_msg}")
        return False


def get_recent_scaling_history():
    """Check AdministrativeActions for recent scaling operations"""
    print(f"[HISTORY] Checking scaling history for file system: {fileSystemId}")
    try:
        response = fsx_client.describe_file_systems(FileSystemIds=[fileSystemId])
        admin_actions = response['FileSystems'][0].get('AdministrativeActions', [])
        print(f"[HISTORY] Found {len(admin_actions)} administrative actions")
        
        scaling_actions = [
            action for action in admin_actions
            if action['AdministrativeActionType'] == 'FILE_SYSTEM_UPDATE'
            and action.get('TargetFileSystemValues', {}).get('StorageCapacity')
        ]
        print(f"[HISTORY] Found {len(scaling_actions)} scaling actions")
        
        if scaling_actions:
            most_recent = max(scaling_actions, key=lambda x: x.get('RequestTime', datetime.min))
            result = {
                'last_scale_time': most_recent.get('RequestTime'),
                'last_target_capacity': most_recent.get('TargetFileSystemValues', {}).get('StorageCapacity'),
                'status': most_recent.get('Status'),
                'history': scaling_actions
            }
            print(f"[HISTORY] Most recent scaling: {result['last_scale_time']}, Target: {result['last_target_capacity']} GiB, Status: {result['status']}")
            return result
        print("[HISTORY] No scaling history found")
        return None
    except Exception as e:
        print(f"Error retrieving scaling history: {e}")
        return None

def get_deployment_info():
    """Retrieve deployment type and HA pair count from FSx API"""
    print(f"[DEPLOYMENT] Retrieving deployment info for file system: {fileSystemId}")
    try:
        response = fsx_client.describe_file_systems(FileSystemIds=[fileSystemId])
        file_system = response['FileSystems'][0]
        ontap_config = file_system['OntapConfiguration']
        
        deployment_type = ontap_config['DeploymentType']
        ha_pairs = ontap_config.get('HAPairs', 1)
        current_capacity = file_system['StorageCapacity']
        
        print(f"[DEPLOYMENT] Type: {deployment_type}, HA Pairs: {ha_pairs}, Current Capacity: {current_capacity} GiB")
        
        return {
            'deployment_type': deployment_type,
            'ha_pairs': ha_pairs,
            'current_capacity': current_capacity
        }
    except Exception as e:
        error_msg = f"[DEPLOYMENT] ERROR: Failed to retrieve deployment info: {e}"
        print(error_msg)
        snsNotify(error_msg)
        raise

def calculate_max_capacity(deployment_type, ha_pairs):
    """Calculate maximum capacity based on deployment type and HA pairs"""
    print(f"[MAX_CAPACITY] Calculating max capacity for {deployment_type} with {ha_pairs} HA pairs")
    
    # Capacity limits in GiB
    FIRST_GEN_MAX = 196608  # 192 TiB
    SECOND_GEN_SINGLE_AZ_PER_HA = 524288  # 512 TiB per HA pair
    SECOND_GEN_SINGLE_AZ_TOTAL_MAX = 1048576  # 1 PiB total maximum
    SECOND_GEN_MULTI_AZ_MAX = 524288  # 512 TiB
    
    if deployment_type in ['SINGLE_AZ_1', 'MULTI_AZ_1']:
        max_capacity = FIRST_GEN_MAX
        print(f"[MAX_CAPACITY] First-generation deployment: {max_capacity} GiB (192 TiB)")
    elif deployment_type == 'SINGLE_AZ_2':
        calculated_max = SECOND_GEN_SINGLE_AZ_PER_HA * ha_pairs
        max_capacity = min(calculated_max, SECOND_GEN_SINGLE_AZ_TOTAL_MAX)
        print(f"[MAX_CAPACITY] SINGLE_AZ_2: {ha_pairs} HA pairs × 512 TiB = {calculated_max} GiB, capped at {max_capacity} GiB")
    elif deployment_type == 'MULTI_AZ_2':
        max_capacity = SECOND_GEN_MULTI_AZ_MAX
        print(f"[MAX_CAPACITY] MULTI_AZ_2: {max_capacity} GiB (512 TiB)")
    else:
        error_msg = f"[MAX_CAPACITY] ERROR: Unknown deployment type: {deployment_type}"
        print(error_msg)
        snsNotify(error_msg)
        raise ValueError(error_msg)
    
    print(f"[MAX_CAPACITY] Final maximum capacity: {max_capacity} GiB")
    return max_capacity

def get_cloudwatch_metrics(metric_name, stat, hours=24):
    """Retrieve CloudWatch metrics for analysis"""
    print(f"[METRICS] Retrieving {metric_name} ({stat}) for last {hours} hours")
    try:
        end_time = datetime.utcnow()
        start_time = end_time - timedelta(hours=hours)
        print(f"[METRICS] Time range: {start_time} to {end_time}")
        
        response = cloudwatch_client.get_metric_statistics(
            Namespace='AWS/FSx',
            MetricName=metric_name,
            Dimensions=[
                {'Name': 'FileSystemId', 'Value': fileSystemId},
                {'Name': 'StorageTier', 'Value': 'SSD'},
                {'Name': 'DataType', 'Value': 'All'}
            ],
            StartTime=start_time,
            EndTime=end_time,
            Period=3600,
            Statistics=[stat]
        )
        
        datapoints = sorted(response['Datapoints'], key=lambda x: x['Timestamp'])
        print(f"[METRICS] Retrieved {len(datapoints)} datapoints")
        if datapoints:
            print(f"[METRICS] First datapoint: {datapoints[0]['Timestamp']}, Last: {datapoints[-1]['Timestamp']}")
        return [dp[stat] for dp in datapoints] if datapoints else []
    except Exception as e:
        print(f"[METRICS] ERROR retrieving {metric_name}: {e}")
        return []

def calculate_growth_rate(storage_history):
    """Calculate storage growth rate from historical data with acceleration detection"""
    print(f"[GROWTH] Analyzing {len(storage_history)} storage datapoints")
    if len(storage_history) < 2:
        print("[GROWTH] Insufficient data (need at least 2 datapoints)")
        return None
    
    oldest = storage_history[0]
    newest = storage_history[-1]
    total_hours = len(storage_history)
    
    # Calculate 7-day average growth rate
    growth_7day = newest - oldest
    growth_rate_per_hour_7day = growth_7day / total_hours
    growth_rate_per_day_7day = growth_rate_per_hour_7day * 24
    
    print(f"[GROWTH] 7-day average: {oldest/1024**3:.2f} GiB → {newest/1024**3:.2f} GiB")
    print(f"[GROWTH] Total growth: {growth_7day/1024**3:.2f} GiB over {total_hours} hours")
    print(f"[GROWTH] 7-day rate: {growth_rate_per_day_7day/1024**3:.2f} GiB/day")
    
    # Calculate recent 24-hour growth rate (acceleration detection)
    growth_rate_per_day_24h = None
    if len(storage_history) >= 24:
        recent_24h = storage_history[-24:]
        growth_24h = recent_24h[-1] - recent_24h[0]
        growth_rate_per_day_24h = growth_24h  # Already 24 hours
        
        print(f"[GROWTH] Recent 24h: {recent_24h[0]/1024**3:.2f} GiB → {recent_24h[-1]/1024**3:.2f} GiB")
        print(f"[GROWTH] 24h rate: {growth_rate_per_day_24h/1024**3:.2f} GiB/day")
        
        # Use the higher rate (detects acceleration)
        if growth_rate_per_day_24h > growth_rate_per_day_7day:
            print(f"[GROWTH] ⚡ Acceleration detected! Using 24h rate ({growth_rate_per_day_24h/1024**3:.2f} GiB/day > {growth_rate_per_day_7day/1024**3:.2f} GiB/day)")
            growth_rate_per_day = growth_rate_per_day_24h
        else:
            print(f"[GROWTH] Using 7-day average (24h rate not higher)")
            growth_rate_per_day = growth_rate_per_day_7day
    else:
        print(f"[GROWTH] Insufficient data for 24h comparison, using 7-day average")
        growth_rate_per_day = growth_rate_per_day_7day
    
    return {
        'total_growth_bytes': growth_7day,
        'growth_rate_per_hour': growth_rate_per_day / 24,
        'growth_rate_per_day': growth_rate_per_day,
        'growth_rate_7day': growth_rate_per_day_7day,
        'growth_rate_24h': growth_rate_per_day_24h if len(storage_history) >= 24 else None
    }

def calculate_intelligent_increment(current_capacity, growth_analysis, max_capacity):
    """Determine optimal scaling increment based on analysis"""
    print(f"[INCREMENT] Starting calculation - Current: {current_capacity} GiB, Max: {max_capacity} GiB")
    base_percent = int(percentIncrease)
    print(f"[INCREMENT] Base percentage: {base_percent}%")
    
    if not growth_analysis:
        print("[INCREMENT] No growth analysis available, using base percentage")
        new_capacity = min(int(current_capacity * (1 + base_percent / 100)), max_capacity)
        result = {
            'increment_percent': base_percent,
            'new_capacity_gib': new_capacity,
            'reasoning': 'insufficient historical data'
        }
        print(f"[INCREMENT] Result: {base_percent}% → {new_capacity} GiB (reason: {result['reasoning']})")
        return result
    
    growth_rate_per_day = growth_analysis.get('growth_rate_per_day', 0)
    # Convert current_capacity from GiB to bytes for comparison
    current_capacity_bytes = current_capacity * (1024**3)
    growth_percent_per_day = (growth_rate_per_day / current_capacity_bytes) * 100
    
    print(f"[INCREMENT] Growth rate: {growth_percent_per_day:.2f}% per day")
    
    # Adjust based on growth velocity using data-driven thresholds
    adjustment = 0.8  # Default to slow growth
    reason = "slow growth (<1%/day)"
    
    for threshold, multiplier, label in GROWTH_THRESHOLDS:
        if growth_percent_per_day > threshold:
            adjustment = multiplier
            reason = label
            break
    
    print(f"[INCREMENT] Scaling adjustment: {adjustment}x ({reason})")
    adjusted_percent = min(maxIncrementPercent, max(10, int(base_percent * adjustment)))
    print(f"[INCREMENT] Adjusted percentage: {adjusted_percent}% (clamped to 10-{maxIncrementPercent}% range)")
    
    # Calculate new capacity
    new_capacity = int(current_capacity * (1 + adjusted_percent / 100))
    print(f"[INCREMENT] Calculated new capacity: {new_capacity} GiB")
    
    if new_capacity > max_capacity:
        print(f"[INCREMENT] Capacity exceeds max ({max_capacity} GiB), capping at maximum")
        new_capacity = max_capacity
    
    print(f"[INCREMENT] Final result: {adjusted_percent}% increase → {new_capacity} GiB")
    
    return {
        'increment_percent': adjusted_percent,
        'new_capacity_gib': new_capacity,
        'reasoning': f"Base {base_percent}% × {adjustment} ({reason})"
    }

def lambda_handler(event, context):
    print("="*80)
    print("[HANDLER] Lambda function invoked")
    print(f"[HANDLER] Event: {json.dumps(event, default=str)}")
    print("="*80)
    
    # NEW: Detect event source
    event_source, event_context = get_event_source(event)
    print(f"[HANDLER] Event source: {event_source}")
    retry_context: dict = {}
    
    # NEW: Handle scheduled retry
    if event_source == 'scheduler':
        print("\n[RETRY] Processing scheduled retry")
        retry_context = event_context
        
        # Validate retry context
        is_valid, reason = validate_retry_context(retry_context)
        if not is_valid:
            msg = f"[RETRY] ✗ Retry validation failed: {reason}. Aborting retry."
            print(msg)
            snsNotify(msg)
            return
        
        print(f"[RETRY] ✓ Retry context valid (Attempt {retry_context['attempt_number']} of {maxRetryAttempts})")
        
        # Get current scaling history
        scaling_history = get_recent_scaling_history()
        
        # Check if scaling is in progress
        if has_in_progress_scaling(scaling_history):
            msg = f"[RETRY] ✗ Scaling operation in progress. Aborting retry (Attempt {retry_context['attempt_number']})."
            print(msg)
            snsNotify(msg)
            return
        
        # Check if same scaling operation
        if not is_same_scaling_operation(retry_context, scaling_history):
            msg = f"[RETRY] ✗ New scaling operation detected. Original request obsolete. Aborting retry (Attempt {retry_context['attempt_number']})."
            print(msg)
            snsNotify(msg)
            return
        
        print("[RETRY] ✓ Retry validation passed. Proceeding with scaling evaluation.")
        
        # Extract context for scaling evaluation
        subject = retry_context.get('original_alarm_subject', 'ALARM: Scheduled Retry')
        # Continue with normal flow below...
    
    # Handle SNS alarm (only receives CloudWatch alarm events via dedicated alarm topic)
    elif event_source == 'sns':
        subject = event['Records'][0]['Sns'].get('Subject', '')
        print(f"[HANDLER] SNS Subject: {subject}")
        print("[HANDLER] ✓ Storage capacity alarm detected - starting scaling evaluation")
    
    # Unknown event
    else:
        print("[HANDLER] Unknown event source. Exiting")
        return
    
    try:
        # Get deployment information
        print("\n[HANDLER] Step 1: Retrieving deployment information...")
        deployment_info = get_deployment_info()
        deployment_type = deployment_info['deployment_type']
        ha_pairs = deployment_info['ha_pairs']
        current_capacity = deployment_info['current_capacity']
        
        # Calculate maximum capacity
        print("\n[HANDLER] Step 2: Calculating maximum capacity...")
        max_capacity = calculate_max_capacity(deployment_type, ha_pairs)
        print(f"[HANDLER] Summary: {deployment_type} with {ha_pairs} HA pairs, current: {current_capacity} GiB, max: {max_capacity} GiB")
        
        # Check for recent scaling operations
        print("\n[HANDLER] Step 3: Checking scaling history...")
        scaling_history = get_recent_scaling_history()
        
        if scaling_history:
            last_scale_time = scaling_history['last_scale_time']
            status = scaling_history['status']
            
            print(f"[HANDLER] Last scaling: {last_scale_time}, Status: {status}")
            
            # Block if scaling is in progress
            if status in ['PENDING', 'IN_PROGRESS']:
                msg = f"[HANDLER] ✗ Scaling already in progress (Status: {status}). Skipping new scaling request."
                print(msg)
                snsNotify(msg)
                return
            
            # Check minimum time between scaling
            if isinstance(last_scale_time, datetime):
                hours_since_last_scale = (datetime.now(last_scale_time.tzinfo) - last_scale_time).total_seconds() / 3600
                print(f"[HANDLER] Time since last scale: {hours_since_last_scale:.1f} hours (minimum: {minHoursBetweenScaling} hours)")
                
                if hours_since_last_scale < minHoursBetweenScaling:
                    msg = f"[HANDLER] ✗ Cooldown period not met. Last scaling was {hours_since_last_scale:.1f} hours ago. Minimum interval is {minHoursBetweenScaling} hours."
                    print(msg)
                    
                    # NEW: Determine attempt number
                    if event_source == 'scheduler':
                        current_attempt = retry_context['attempt_number']
                        print(f"[RETRY] Current attempt: {current_attempt} of {maxRetryAttempts}")
                    else:
                        current_attempt = 0  # Original request
                    
                    # NEW: Check if should retry again
                    should_retry, next_attempt = should_retry_again(current_attempt, maxRetryAttempts)
                    
                    if should_retry:
                        print(f"\n[RETRY] Scheduling retry attempt {next_attempt}...")
                        
                        # Run cleanup
                        cleanup_old_schedules(fileSystemId, scheduleCleanupAgeDays)
                        
                        # Build retry context (preserve original context if retry)
                        if event_source == 'scheduler':
                            # Preserve original context, increment attempt
                            new_retry_context = retry_context.copy()
                            new_retry_context['attempt_number'] = next_attempt
                        else:
                            # Build new context for first retry
                            # Get growth analysis if intelligent scaling enabled
                            growth_analysis = {}
                            if enableIntelligentScaling:
                                try:
                                    storage_history = get_cloudwatch_metrics('StorageUsed', 'Average', hours=168)
                                    growth_analysis = calculate_growth_rate(storage_history)
                                except:
                                    pass  # Use empty dict if metrics unavailable
                            
                            new_retry_context = build_retry_context(
                                attempt_number=next_attempt,
                                last_scale_time=last_scale_time,
                                subject=subject,
                                alarm_reason="Storage capacity threshold exceeded",
                                current_capacity=current_capacity,
                                deployment_info=deployment_info,
                                growth_analysis=growth_analysis
                            )
                        
                        # Calculate retry time for notification
                        if event_source == 'scheduler':
                            # Consecutive retry - use short delay
                            retry_time = datetime.now(timezone.utc) + timedelta(minutes=retryDelayMinutes)
                        else:
                            # First retry - wait for cooldown + buffer
                            retry_time = last_scale_time + timedelta(hours=minHoursBetweenScaling, minutes=retryBufferMinutes)
                        
                        # Schedule retry
                        retry_scheduled = schedule_retry(
                            last_scale_time if event_source != 'scheduler' else datetime.now(timezone.utc),
                            new_retry_context,
                            next_attempt,
                            context.invoked_function_arn
                        )
                        
                        if retry_scheduled:
                            msg += f"\n\n[RETRY] ✓ Retry attempt {next_attempt} scheduled for {retry_time.strftime('%Y-%m-%d %H:%M:%S')} UTC"
                            msg += f"\n[RETRY] Attempt {next_attempt} of {maxRetryAttempts}"
                        else:
                            msg += f"\n\n[RETRY] ✗ Failed to schedule retry attempt {next_attempt}. Manual intervention required."
                    else:
                        msg += f"\n\n[RETRY] ✗ Maximum retry attempts ({maxRetryAttempts}) reached. No further retries will be scheduled."
                        msg += f"\n[RETRY] Manual intervention required to scale file system."
                    
                    snsNotify(msg)
                    return
                print(f"[HANDLER] ✓ Cooldown period satisfied")
        else:
            print("[HANDLER] No previous scaling history found")
        
        # Intelligent scaling analysis
        if enableIntelligentScaling:
            print("\n[HANDLER] Step 4: Performing intelligent scaling analysis...")
            
            storage_history = get_cloudwatch_metrics('StorageUsed', 'Average', hours=168)  # 7 days
            print(f"[HANDLER] Retrieved {len(storage_history)} storage datapoints")
            
            growth_analysis = calculate_growth_rate(storage_history)
            
            print("\n[HANDLER] Step 5: Calculating scaling increment...")
            scaling_decision = calculate_intelligent_increment(current_capacity, growth_analysis, max_capacity)
            target_capacity = scaling_decision['new_capacity_gib']
            increment_percent = scaling_decision['increment_percent']
            reasoning = scaling_decision['reasoning']
            print(f"[HANDLER] ✓ Intelligent scaling decision: {increment_percent}% increase to {target_capacity} GiB")
            print(f"[HANDLER] Reasoning: {reasoning}")
        else:
            print("\n[HANDLER] Step 5: Using fixed increment (intelligent scaling disabled)...")
            increment_percent = min(maxIncrementPercent, int(percentIncrease))
            target_capacity = min(math.ceil(current_capacity * (1 + increment_percent / 100)), max_capacity)
            reasoning = f"fixed {increment_percent}% increment"
            print(f"[HANDLER] Fixed increment: {increment_percent}% → {target_capacity} GiB")
        
        print(f"\n[HANDLER] Step 6: Validating target capacity...")
        print(f"[HANDLER] Target: {target_capacity} GiB ({increment_percent}% increase from {current_capacity} GiB)")
        
        # Check if already at maximum
        if target_capacity >= max_capacity:
            msg = f"[HANDLER] ✗ Already at or near maximum capacity ({current_capacity} GiB / {max_capacity} GiB max). Cannot scale further."
            print(msg)
            snsNotify(msg)
            return
        
        print(f"[HANDLER] ✓ Target capacity validated ({target_capacity} GiB < {max_capacity} GiB max)")
        
        # Execute scaling
        print("\n[HANDLER] Step 7: Executing scaling operation...")
        print(f"[HANDLER] Calling FSx UpdateFileSystem API...")
        print(f"[HANDLER] FileSystemId: {fileSystemId}, StorageCapacity: {target_capacity} GiB")
        
        update_response = fsx_client.update_file_system(
            FileSystemId=fileSystemId,
            StorageCapacity=target_capacity
        )
        
        action = update_response['FileSystem']['AdministrativeActions'][0]
        action_type = action['AdministrativeActionType']
        action_status = action['Status']
        
        print(f"[HANDLER] ✓ Scaling operation initiated successfully")
        print(f"[HANDLER] Action Type: {action_type}, Status: {action_status}")
        
        msg = f"""✓ Scaling initiated for {fileSystemId}

Deployment: {deployment_type} ({ha_pairs} HA pairs)
Current capacity: {current_capacity} GiB
New capacity: {target_capacity} GiB
Increment: {increment_percent}%
Reasoning: {reasoning}
Maximum capacity: {max_capacity} GiB

Action: {action_type}
Status: {action_status}

The scaling operation will complete in 5-10 minutes."""
        
        print("\n[HANDLER] Sending success notification...")
        print(msg)
        snsNotify(msg)
        print("\n[HANDLER] ✓ Lambda execution completed successfully")
        print("="*80)
        
    except Exception as e:
        error_msg = f"[HANDLER] ✗ ERROR during scaling operation: {str(e)}"
        print(error_msg)
        print("="*80)
        snsNotify(error_msg)
        raise

    return
