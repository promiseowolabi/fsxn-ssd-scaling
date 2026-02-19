#!/bin/bash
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
set -euo pipefail

# FSx ONTAP Intelligent SSD Scaling - Deployment Script
# Usage: ./deploy.sh <file-system-id> <email> <s3-bucket> [region] [stack-name]

FILE_SYSTEM_ID="${1:?Usage: ./deploy.sh <file-system-id> <email> <s3-bucket> [region] [stack-name]}"
EMAIL="${2:?Usage: ./deploy.sh <file-system-id> <email> <s3-bucket> [region] [stack-name]}"
S3_BUCKET="${3:?Usage: ./deploy.sh <file-system-id> <email> <s3-bucket> [region] [stack-name]}"
REGION="${4:-eu-west-1}"
STACK_NAME="${5:-fsx-scaling}"
S3_KEY="fsx/DynamicScaling/lambda_function.zip"

echo "=== FSx ONTAP Intelligent SSD Scaling ==="
echo "File System: $FILE_SYSTEM_ID"
echo "Email:       $EMAIL"
echo "S3 Bucket:   $S3_BUCKET"
echo "Region:      $REGION"
echo "Stack:       $STACK_NAME"
echo ""

# Package Lambda
echo "Packaging Lambda function..."
zip -qj lambda_package.zip lambda_function.py
echo "✅ Lambda packaged"

# Upload to S3
echo "Uploading to s3://$S3_BUCKET/$S3_KEY..."
aws s3 cp lambda_package.zip "s3://$S3_BUCKET/$S3_KEY" --region "$REGION"
echo "✅ Uploaded to S3"

# Deploy or update CloudFormation stack
echo "Deploying CloudFormation stack..."
if aws cloudformation describe-stacks --stack-name "$STACK_NAME" --region "$REGION" &>/dev/null; then
    echo "Stack exists — updating..."
    aws cloudformation update-stack \
        --stack-name "$STACK_NAME" \
        --template-body file://FSxOntapDynamicStorageScaling.yaml \
        --capabilities CAPABILITY_NAMED_IAM \
        --parameters \
            ParameterKey=LambdaS3Bucket,ParameterValue="$S3_BUCKET" \
            ParameterKey=LambdaS3Key,ParameterValue="$S3_KEY" \
            ParameterKey=FileSystemId,ParameterValue="$FILE_SYSTEM_ID" \
            ParameterKey=EmailAddress,ParameterValue="$EMAIL" \
            ParameterKey=LowFreeDataStorageCapacityThreshold,ParameterValue=80 \
        --region "$REGION"
    echo "Waiting for stack update..."
    aws cloudformation wait stack-update-complete --stack-name "$STACK_NAME" --region "$REGION"
else
    echo "Creating new stack..."
    aws cloudformation create-stack \
        --stack-name "$STACK_NAME" \
        --template-body file://FSxOntapDynamicStorageScaling.yaml \
        --capabilities CAPABILITY_NAMED_IAM \
        --parameters \
            ParameterKey=LambdaS3Bucket,ParameterValue="$S3_BUCKET" \
            ParameterKey=LambdaS3Key,ParameterValue="$S3_KEY" \
            ParameterKey=FileSystemId,ParameterValue="$FILE_SYSTEM_ID" \
            ParameterKey=EmailAddress,ParameterValue="$EMAIL" \
            ParameterKey=LowFreeDataStorageCapacityThreshold,ParameterValue=80 \
        --region "$REGION"
    echo "Waiting for stack creation..."
    aws cloudformation wait stack-create-complete --stack-name "$STACK_NAME" --region "$REGION"
fi
echo "✅ Stack deployed"

# Clean up
rm -f lambda_package.zip

echo ""
echo "=== Deployment Complete ==="
echo "Confirm your SNS subscription via the email sent to $EMAIL"
echo ""
echo "Monitor: aws logs tail /aws/lambda/$STACK_NAME --follow --region $REGION"
