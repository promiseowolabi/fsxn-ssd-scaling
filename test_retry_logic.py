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

import unittest
from unittest.mock import patch, MagicMock, Mock
from datetime import datetime, timezone, timedelta
from botocore.exceptions import ClientError
import sys
import os

# Add parent directory to path to import lambda function
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Set required environment variables before importing
os.environ['fileSystemId'] = 'fs-test123'
os.environ['snsTopicArn'] = 'arn:aws:sns:us-east-1:123456789012:test-topic'
os.environ['percentIncrease'] = '20'
os.environ['schedulerRoleArn'] = 'arn:aws:iam::123456789012:role/TestSchedulerRole'

# Import functions to test
from lambda_function import (
    get_event_source,
    validate_retry_context,
    is_same_scaling_operation,
    has_in_progress_scaling,
    should_retry_again
)


class TestEventSourceDetection(unittest.TestCase):
    """Test suite for event source detection"""
    
    def test_sns_event_detected(self):
        """SNS alarm event should be detected"""
        event = {
            'Records': [{
                'EventSource': 'aws:sns',
                'Sns': {'Subject': 'ALARM', 'Message': '{}'}
            }]
        }
        source, context = get_event_source(event)
        self.assertEqual(source, 'sns')
        self.assertEqual(context, event)
    
    def test_scheduler_event_detected(self):
        """EventBridge Scheduler event should be detected"""
        retry_ctx = {'file_system_id': 'fs-test', 'attempt_number': 1}
        event = {
            'source': 'eventbridge.scheduler',
            'retry_context': retry_ctx
        }
        source, context = get_event_source(event)
        self.assertEqual(source, 'scheduler')
        self.assertEqual(context, retry_ctx)
    
    def test_unknown_event_detected(self):
        """Unknown event format should be detected"""
        event = {'unknown': 'format'}
        source, context = get_event_source(event)
        self.assertEqual(source, 'unknown')


class TestRetryContextValidation(unittest.TestCase):
    """Test suite for retry context validation"""
    
    def test_valid_retry_context(self):
        """Valid retry context should pass validation"""
        context = {
            'file_system_id': 'fs-test123',
            'attempt_number': 1,
            'original_scaling_request_time': '2026-02-13T10:00:00+00:00'
        }
        with patch('lambda_function.fileSystemId', 'fs-test123'):
            is_valid, reason = validate_retry_context(context)
        self.assertTrue(is_valid)
        self.assertEqual(reason, "Valid")
    
    def test_missing_required_field(self):
        """Missing required field should fail validation"""
        context = {'file_system_id': 'fs-test123'}
        is_valid, reason = validate_retry_context(context)
        self.assertFalse(is_valid)
        self.assertIn('Missing', reason)
    
    def test_attempt_exceeds_maximum(self):
        """Attempt number exceeding maximum should fail validation"""
        context = {
            'file_system_id': 'fs-test123',
            'attempt_number': 13,
            'original_scaling_request_time': '2026-02-13T10:00:00+00:00'
        }
        is_valid, reason = validate_retry_context(context)
        self.assertFalse(is_valid)
        self.assertIn('exceeds maximum', reason)
    
    def test_file_system_id_mismatch(self):
        """File system ID mismatch should fail validation"""
        context = {
            'file_system_id': 'fs-wrong',
            'attempt_number': 1,
            'original_scaling_request_time': '2026-02-13T10:00:00+00:00'
        }
        with patch('lambda_function.fileSystemId', 'fs-test123'):
            is_valid, reason = validate_retry_context(context)
        self.assertFalse(is_valid)
        self.assertIn('mismatch', reason)


class TestScalingOperationComparison(unittest.TestCase):
    """Test suite for scaling operation comparison"""
    
    def test_same_scaling_operation(self):
        """Same RequestTime should indicate same operation"""
        retry_context = {
            'original_scaling_request_time': '2026-02-12T12:53:57.436000+00:00'
        }
        current_history = {
            'last_scale_time': datetime.fromisoformat('2026-02-12T12:53:57.436000+00:00')
        }
        result = is_same_scaling_operation(retry_context, current_history)
        self.assertTrue(result)
    
    def test_different_scaling_operation(self):
        """Different RequestTime should indicate different operation"""
        retry_context = {
            'original_scaling_request_time': '2026-02-12T08:00:00.000000+00:00'
        }
        current_history = {
            'last_scale_time': datetime.fromisoformat('2026-02-12T12:53:57.436000+00:00')
        }
        result = is_same_scaling_operation(retry_context, current_history)
        self.assertFalse(result)
    
    def test_no_current_history(self):
        """No current history should be safe to proceed"""
        retry_context = {
            'original_scaling_request_time': '2026-02-12T08:00:00.000000+00:00'
        }
        result = is_same_scaling_operation(retry_context, None)
        self.assertTrue(result)


class TestInProgressDetection(unittest.TestCase):
    """Test suite for in-progress operation detection"""
    
    def test_pending_status_detected(self):
        """PENDING status should be detected as in-progress"""
        history = {'status': 'PENDING'}
        result = has_in_progress_scaling(history)
        self.assertTrue(result)
    
    def test_in_progress_status_detected(self):
        """IN_PROGRESS status should be detected"""
        history = {'status': 'IN_PROGRESS'}
        result = has_in_progress_scaling(history)
        self.assertTrue(result)
    
    def test_completed_status_not_in_progress(self):
        """COMPLETED status should not be in-progress"""
        history = {'status': 'COMPLETED'}
        result = has_in_progress_scaling(history)
        self.assertFalse(result)
    
    def test_no_history_not_in_progress(self):
        """No history should not be in-progress"""
        result = has_in_progress_scaling(None)
        self.assertFalse(result)


class TestRetryDecisionLogic(unittest.TestCase):
    """Test suite for retry decision logic"""
    
    def test_should_retry_within_limit(self):
        """Should retry when within attempt limit"""
        should_retry, next_attempt = should_retry_again(5, max_attempts=12)
        self.assertTrue(should_retry)
        self.assertEqual(next_attempt, 6)
    
    def test_should_not_retry_at_limit(self):
        """Should not retry when at attempt limit"""
        should_retry, next_attempt = should_retry_again(12, max_attempts=12)
        self.assertFalse(should_retry)
        self.assertEqual(next_attempt, 12)
    
    def test_should_not_retry_beyond_limit(self):
        """Should not retry when beyond attempt limit"""
        should_retry, next_attempt = should_retry_again(13, max_attempts=12)
        self.assertFalse(should_retry)
        self.assertEqual(next_attempt, 13)


if __name__ == '__main__':
    # Run tests with verbose output
    unittest.main(verbosity=2)
