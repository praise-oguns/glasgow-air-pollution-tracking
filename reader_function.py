# ============================================================
# GLASGOW AIR QUALITY PROJECT — reader_function.py
#
# Reads the latest air quality result from DynamoDB and
# returns it as JSON. The website calls this via API Gateway.
# ============================================================

import boto3
import json
from datetime import datetime, timezone
from decimal import Decimal
from boto3.dynamodb.conditions import Key


def decimal_to_float(obj):
    """DynamoDB stores numbers as Decimal, so convert back to float for JSON."""
    if isinstance(obj, Decimal):
        return float(obj)
    raise TypeError


def lambda_handler(event, context):
    """Returns the newest air quality reading for today."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    table    = dynamodb.Table("glasgow-air-quality-v2")

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    response = table.query(
        KeyConditionExpression=Key("date").eq(today),
        ScanIndexForward=False,  # newest first
        Limit=1
    )
    items = response.get("Items", [])
    item  = items[0] if items else None

    if not item:
        return {
            "statusCode": 404,
            "headers": {"Access-Control-Allow-Origin": "*"},
            "body": json.dumps({"error": "No data for today yet"})
        }

    return {
        "statusCode": 200,
        "headers": {"Access-Control-Allow-Origin": "*"},
        "body": json.dumps(item, default=decimal_to_float)
    }