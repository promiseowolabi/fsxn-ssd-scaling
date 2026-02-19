#!/usr/bin/env python3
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
"""
Test suite for intelligent FSx ONTAP scaling logic
"""

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch, MagicMock
import sys
import os

# Mock boto3 before importing
sys.modules['boto3'] = MagicMock()

# Mock environment variables before importing lambda function
os.environ['fileSystemId'] = 'fs-0123456789abcdef0'
os.environ['percentIncrease'] = '20'
os.environ['snsTopicArn'] = 'arn:aws:sns:us-east-1:123456789012:test-topic'
os.environ['minHoursBetweenScaling'] = '6'
os.environ['enableIntelligentScaling'] = 'true'
os.environ['AWS_DATA_PATH'] = '/tmp'

# Import after setting env vars
import lambda_function as lambda_func

class TestScalingHistory(unittest.TestCase):
    """Test scaling history detection"""
    
    @patch('lambda_function.fsx_client')
    def test_recent_scaling_blocks_new_request(self, mock_fsx):
        """Verify that in-progress scaling blocks new requests"""
        mock_fsx.describe_file_systems.return_value = {
            'FileSystems': [{
                'StorageCapacity': 10240,
                'AdministrativeActions': [{
                    'AdministrativeActionType': 'FILE_SYSTEM_UPDATE',
                    'Status': 'IN_PROGRESS',
                    'RequestTime': datetime.now(timezone.utc),
                    'TargetFileSystemValues': {'StorageCapacity': 12288}
                }]
            }]
        }
        
        history = lambda_func.get_recent_scaling_history()
        
        self.assertIsNotNone(history)
        self.assertEqual(history['status'], 'IN_PROGRESS')
        self.assertEqual(history['last_target_capacity'], 12288)
    
    @patch('lambda_function.fsx_client')
    def test_minimum_time_between_scales(self, mock_fsx):
        """Verify minimum time enforcement between scaling operations"""
        recent_time = datetime.now(timezone.utc) - timedelta(hours=3)
        
        mock_fsx.describe_file_systems.return_value = {
            'FileSystems': [{
                'StorageCapacity': 10240,
                'AdministrativeActions': [{
                    'AdministrativeActionType': 'FILE_SYSTEM_UPDATE',
                    'Status': 'COMPLETED',
                    'RequestTime': recent_time,
                    'TargetFileSystemValues': {'StorageCapacity': 10240}
                }]
            }]
        }
        
        history = lambda_func.get_recent_scaling_history()
        hours_since = (datetime.now(timezone.utc) - history['last_scale_time']).total_seconds() / 3600
        
        self.assertLess(hours_since, 6)  # Should be less than minimum

class TestGrowthRateCalculation(unittest.TestCase):
    """Test growth rate analysis"""
    
    def test_rapid_growth_detection(self):
        """Test detection of rapid storage growth"""
        # Simulate 24 hours of data, growing 15% per day
        base = 1000 * 1024**3  # 1000 GiB in bytes
        growth_per_hour = (base * 0.15) / 24
        storage_history = [base + (growth_per_hour * i) for i in range(24)]
        
        result = lambda_func.calculate_growth_rate(storage_history)
        
        self.assertIsNotNone(result)
        growth_percent_per_day = (result['growth_rate_per_day'] / base) * 100
        self.assertGreater(growth_percent_per_day, 10)  # Rapid growth threshold
    
    def test_slow_growth_detection(self):
        """Test detection of slow storage growth"""
        base = 1000 * 1024**3
        growth_per_hour = (base * 0.005) / 24  # 0.5% per day
        storage_history = [base + (growth_per_hour * i) for i in range(24)]
        
        result = lambda_func.calculate_growth_rate(storage_history)
        
        growth_percent_per_day = (result['growth_rate_per_day'] / base) * 100
        self.assertLess(growth_percent_per_day, 1)  # Slow growth threshold
    
    def test_extreme_growth_detection(self):
        """Test detection of extreme storage growth (>20%/day)"""
        base = 1000 * 1024**3
        growth_per_hour = (base * 0.25) / 24  # 25% per day
        storage_history = [base + (growth_per_hour * i) for i in range(24)]
        
        result = lambda_func.calculate_growth_rate(storage_history)
        
        growth_percent_per_day = (result['growth_rate_per_day'] / base) * 100
        self.assertGreater(growth_percent_per_day, 20)  # Extreme growth threshold

class TestIntelligentIncrement(unittest.TestCase):
    """Test intelligent scaling increment calculation"""
    
    def test_rapid_growth_increases_increment(self):
        """Rapid growth should result in larger scaling increment"""
        current_capacity = 10240  # GiB
        max_capacity = 196608  # 192 TiB
        growth_analysis = {
            'growth_rate_per_day': current_capacity * 0.12 * 1024**3,  # 12% per day
            'total_growth_bytes': current_capacity * 0.12 * 1024**3
        }
        
        result = lambda_func.calculate_intelligent_increment(current_capacity, growth_analysis, max_capacity)
        
        self.assertGreater(result['increment_percent'], 20)  # Should be more than base 20%
        self.assertLessEqual(result['increment_percent'], 100)  # But capped at 100%
    
    def test_slow_growth_decreases_increment(self):
        """Slow growth should result in smaller scaling increment"""
        current_capacity = 10240  # GiB
        max_capacity = 196608
        current_capacity_bytes = current_capacity * (1024**3)
        growth_analysis = {
            'growth_rate_per_day': current_capacity_bytes * 0.005,  # 0.5% per day in bytes
            'total_growth_bytes': current_capacity_bytes * 0.005
        }
        
        result = lambda_func.calculate_intelligent_increment(current_capacity, growth_analysis, max_capacity)
        
        self.assertLess(result['increment_percent'], 20)  # Should be less than base 20%
        self.assertGreaterEqual(result['increment_percent'], 10)  # But not below minimum 10%
    
    def test_extreme_growth_multiplier(self):
        """Extreme growth (>20%/day) should use 5.0x multiplier"""
        current_capacity = 10240
        max_capacity = 196608
        growth_analysis = {
            'growth_rate_per_day': current_capacity * 0.25 * 1024**3,  # 25% per day
            'total_growth_bytes': current_capacity * 0.25 * 1024**3
        }
        
        result = lambda_func.calculate_intelligent_increment(current_capacity, growth_analysis, max_capacity)
        
        self.assertEqual(result['increment_percent'], 100)  # Should hit 100% max (20% * 5.0 = 100%)
        self.assertIn('extreme', result['reasoning'].lower())

class TestDeploymentDetection(unittest.TestCase):
    """Test deployment type detection"""
    
    @patch('lambda_function.fsx_client')
    def test_single_az_1_detection(self, mock_fsx):
        """Test SINGLE_AZ_1 deployment type detection"""
        mock_fsx.describe_file_systems.return_value = {
            'FileSystems': [{
                'StorageCapacity': 1024,
                'OntapConfiguration': {
                    'DeploymentType': 'SINGLE_AZ_1',
                    'HAPairs': 1
                }
            }]
        }
        
        info = lambda_func.get_deployment_info()
        
        self.assertEqual(info['deployment_type'], 'SINGLE_AZ_1')
        self.assertEqual(info['ha_pairs'], 1)
        self.assertEqual(info['current_capacity'], 1024)
    
    @patch('lambda_function.fsx_client')
    def test_single_az_2_detection(self, mock_fsx):
        """Test SINGLE_AZ_2 deployment type detection"""
        mock_fsx.describe_file_systems.return_value = {
            'FileSystems': [{
                'StorageCapacity': 2048,
                'OntapConfiguration': {
                    'DeploymentType': 'SINGLE_AZ_2',
                    'HAPairs': 2
                }
            }]
        }
        
        info = lambda_func.get_deployment_info()
        
        self.assertEqual(info['deployment_type'], 'SINGLE_AZ_2')
        self.assertEqual(info['ha_pairs'], 2)

class TestMaxCapacityCalculation(unittest.TestCase):
    """Test maximum capacity calculation"""
    
    def test_first_gen_capacity(self):
        """First-gen should have 192 TiB max"""
        max_cap = lambda_func.calculate_max_capacity('SINGLE_AZ_1', 1)
        self.assertEqual(max_cap, 196608)  # 192 TiB in GiB
        
        max_cap = lambda_func.calculate_max_capacity('MULTI_AZ_1', 1)
        self.assertEqual(max_cap, 196608)
    
    def test_second_gen_multi_az_capacity(self):
        """Second-gen Multi-AZ should have 512 TiB max"""
        max_cap = lambda_func.calculate_max_capacity('MULTI_AZ_2', 1)
        self.assertEqual(max_cap, 524288)  # 512 TiB in GiB
    
    def test_second_gen_single_az_with_multiple_ha_pairs(self):
        """Second-gen Single-AZ should calculate based on HA pairs"""
        max_cap = lambda_func.calculate_max_capacity('SINGLE_AZ_2', 2)
        self.assertEqual(max_cap, 1048576)  # 2 * 512 TiB = 1 PiB
    
    def test_second_gen_single_az_max_enforcement(self):
        """Second-gen Single-AZ should cap at 1 PiB"""
        max_cap = lambda_func.calculate_max_capacity('SINGLE_AZ_2', 12)
        self.assertEqual(max_cap, 1048576)  # Capped at 1 PiB

class TestScalingLimits(unittest.TestCase):
    """Test scaling limit enforcement"""
    
    def test_max_capacity_enforcement_first_gen(self):
        """Verify capacity capped at first-gen max (192 TiB)"""
        current_capacity = 190000
        max_capacity = 196608  # First-gen max
        growth_analysis = {
            'growth_rate_per_day': current_capacity * 0.10 * 1024**3,
            'total_growth_bytes': current_capacity * 0.10 * 1024**3
        }
        
        result = lambda_func.calculate_intelligent_increment(current_capacity, growth_analysis, max_capacity)
        
        self.assertLessEqual(result['new_capacity_gib'], max_capacity)
    
    def test_max_capacity_enforcement_second_gen(self):
        """Verify capacity capped at second-gen max (512 TiB)"""
        current_capacity = 500000
        max_capacity = 524288  # Second-gen Multi-AZ max
        growth_analysis = {
            'growth_rate_per_day': current_capacity * 0.10 * 1024**3,
            'total_growth_bytes': current_capacity * 0.10 * 1024**3
        }
        
        result = lambda_func.calculate_intelligent_increment(current_capacity, growth_analysis, max_capacity)
        
        self.assertLessEqual(result['new_capacity_gib'], max_capacity)

class TestEventHandling(unittest.TestCase):
    """Test Lambda event handling"""
    
    @patch('lambda_function.snsNotify')
    @patch('lambda_function.fsx_client')
    def test_non_alarm_event_ignored(self, mock_fsx, mock_sns):
        """Unknown event format should not trigger scaling"""
        event = {
            'Records': [{
                'Sns': {
                    'Subject': 'Some other notification',
                    'Message': 'Test'
                }
            }]
        }
        
        result = lambda_func.lambda_handler(event, None)
        
        mock_fsx.update_file_system.assert_not_called()
        self.assertIsNone(result)

def run_tests():
    """Run all tests and generate report"""
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromModule(sys.modules[__name__])
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    
    print("\n" + "="*70)
    print("TEST SUMMARY")
    print("="*70)
    print(f"Tests run: {result.testsRun}")
    print(f"Successes: {result.testsRun - len(result.failures) - len(result.errors)}")
    print(f"Failures: {len(result.failures)}")
    print(f"Errors: {len(result.errors)}")
    print("="*70)
    
    return result.wasSuccessful()

if __name__ == '__main__':
    success = run_tests()
    sys.exit(0 if success else 1)
