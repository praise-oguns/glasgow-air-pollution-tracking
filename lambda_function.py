# ============================================================
# GLASGOW AIR QUALITY PROJECT — lambda_function.py
#
# Fetches live air quality data from Glasgow Townhead,
# translates the numbers into plain English ratings,
# saves to DynamoDB, and sends alerts if air quality is poor.
# ============================================================

import requests      # makes web requests to the OpenAQ API
from decimal import Decimal  # DynamoDB doesn't accept floats — we convert to Decimal before saving
import boto3         # AWS SDK — lets Python talk to DynamoDB, SNS, etc.
import json          # converts Python dictionaries to JSON strings
import os            # reads environment variables (API key stored securely here)
from datetime import datetime, timezone  # used to timestamp each reading

# --- Station settings ---
LOCATION_ID = 2574  # Glasgow Townhead — official UK monitoring station, covers all 4 pollutants

# The /latest endpoint only returns sensor IDs, not names.
# This dictionary maps each ID to its pollutant name.
SENSOR_NAMES = {
    5079312: "NO2",
    5079313: "PM2.5",
    5079314: "O3",
    5079315: "PM10"
}

# --- DEFRA air quality thresholds (µg/m³) ---
# Values based on the UK Daily Air Quality Index.
# Each pollutant has three limits — anything above "Poor" is classified as "Very Poor".
THRESHOLDS = {
    "NO2":   {"Good": 40,  "Moderate": 80,  "Poor": 120},
    "PM2.5": {"Good": 10,  "Moderate": 20,  "Poor": 35},
    "PM10":  {"Good": 20,  "Moderate": 40,  "Poor": 50},
    "O3":    {"Good": 60,  "Moderate": 100, "Poor": 140},
}

# --- Plain English advice shown to users on the website ---
ADVICE = {
    "Good":      "Air is clean. Fine for running, walking, and opening windows.",
    "Moderate":  "Acceptable for most. Sensitive people (asthma, elderly) take care.",
    "Poor":      "Avoid heavy outdoor exercise. Keep windows closed.",
    "Very Poor": "Stay indoors if possible. Especially bad for vulnerable people.",
}


def classify(pollutant, value):
    """Converts a raw µg/m³ reading into a band: Good, Moderate, Poor, or Very Poor."""
    limits = THRESHOLDS.get(pollutant)

    if limits is None:
        return "Unknown"  # pollutant not in our thresholds dictionary

    if value <= limits["Good"]:
        return "Good"
    elif value <= limits["Moderate"]:
        return "Moderate"
    elif value <= limits["Poor"]:
        return "Poor"
    else:
        return "Very Poor"  # above the highest threshold


def overall_rating(readings):
    """Returns the worst rating across all pollutants.
    One bad pollutant makes the whole reading bad — we never average them out."""
    ranking = ["Good", "Moderate", "Poor", "Very Poor"]
    worst = "Good"  # start optimistic, downgrade if needed

    for pollutant, value in readings.items():
        band = classify(pollutant, value)
        if ranking.index(band) > ranking.index(worst):
            worst = band  # found something worse — update overall rating

    return worst


def fetch_glasgow_data():
    """Calls the OpenAQ API and returns a dict of pollutant readings e.g. {"NO2": 9.0}.
    Returns None if the request fails for any reason."""
    url     = f"https://api.openaq.org/v3/locations/{LOCATION_ID}/latest"
    api_key = os.environ.get("OPENAQ_API_KEY")  # read from Lambda environment variables
    headers = {"X-API-Key": api_key}

    try:
        response = requests.get(url, headers=headers, timeout=10)
        # timeout=10 — give up if OpenAQ doesn't respond within 10 seconds
        response.raise_for_status()
        # raise_for_status() crashes loudly on bad status codes like 401 or 500
        # better to fail visibly than silently return wrong data

        readings = {}
        for sensor in response.json()["results"]:
            name = SENSOR_NAMES.get(sensor["sensorsId"])  # look up pollutant name by sensor ID
            if name:
                readings[name] = sensor["value"]

        return readings

    except Exception as e:
        print(f"Error fetching data: {e}")  # logged to CloudWatch for debugging
        return None


def save_to_dynamodb(result):
    """Saves the air quality result to DynamoDB for historical tracking."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    table    = dynamodb.Table("glasgow-air-quality-v2")

    # DynamoDB rejects Python floats — we convert readings to Decimal first.
    # We work on a copy so the original result keeps its floats for JSON serialization.
    item = result.copy()
    item["readings"] = {k: Decimal(str(v)) for k, v in result["readings"].items()}

    table.put_item(Item=item)


def send_alert(rating, advice):
    """Sends an email alert via SNS when air quality is Poor or Very Poor."""
    sns = boto3.client("sns", region_name="us-east-1")

    topic_arn = "arn:aws:sns:us-east-1:772721870947:glasgow-air-quality-alerts"
    # topic_arn is the unique address of our SNS topic — subscribers get notified when we publish to it

    sns.publish(
        TopicArn=topic_arn,
        Subject=f"Glasgow Air Quality Alert — {rating}",
        Message=f"Air quality in Glasgow is currently {rating}.\n\n{advice}\n\nCheck the latest readings at your website."
    )


def lambda_handler(event, context):
    """
    Entry point for AWS Lambda. Lambda calls this automatically on a schedule set by EventBridge.
    'event' and 'context' are injected by AWS — we don't use them here but Lambda requires them.
    """
    print("Fetching Glasgow air quality data...")

    readings = fetch_glasgow_data()

    if readings is None:
        # API call failed — return error response and stop here
        return {
            "statusCode": 500,
            "body": json.dumps({"error": "Failed to fetch air quality data"})
        }

    rating = overall_rating(readings)

    # Build the result object — this gets saved to DynamoDB and returned as the response
    result = {
        "date":      datetime.now(timezone.utc).strftime("%Y-%m-%d"),       # partition key in DynamoDB
        "city":      "Glasgow",
        "station":   "Glasgow Townhead",
        "rating":    rating,
        "advice":    ADVICE[rating],
        "readings":  readings,                                               # raw pollutant values
        "fetchedAt": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    }

    save_to_dynamodb(result)  # persist to database

    # Only send an alert if air quality is bad — no point emailing for Good or Moderate
    if rating in ["Poor", "Very Poor"]:
        send_alert(rating, result["advice"])
        print(f"Alert sent — air quality is {rating}")

    print(json.dumps(result, indent=2))  # logged to CloudWatch for visibility

    return {
        "statusCode": 200,
        "body": json.dumps(result)  # returned to whatever triggered Lambda (EventBridge, test, etc.)
    }