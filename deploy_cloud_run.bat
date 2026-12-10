@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

set "GCLOUD_CMD=C:\Users\harad\AppData\Local\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd"
if not exist "%GCLOUD_CMD%" set "GCLOUD_CMD=gcloud.cmd"

set "CLOUDSDK_METRICS_ENVIRONMENT=datacloud.antigravity"

echo Deploying indoor-football-booking to Google Cloud Run...
call "%GCLOUD_CMD%" run deploy indoor-football-booking ^
  --source . ^
  --project gen-lang-client-0353962024 ^
  --region asia-northeast1 ^
  --platform managed ^
  --allow-unauthenticated ^
  --min-instances 0 ^
  --max-instances 1 ^
  --memory 512Mi ^
  --cpu 1 ^
  --cpu-throttling ^
  --concurrency 20 ^
  --timeout 300

if errorlevel 1 (
  echo Deployment failed.
  pause
  exit /b 1
)

echo Deployment completed.
pause
exit /b 0
