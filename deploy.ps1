# Deploy UseFirst to Google Cloud Run.
# Before running: gcloud auth login, and gcloud config set project YOUR_PROJECT_ID
# The Cloud Run service account needs the "Vertex AI User" role for Gemini.
param(
  [string]$Region = "asia-south1",
  [string]$Model = "gemini-2.5-flash"
)
$project = (gcloud config get-value project).Trim()
if (-not $project) { Write-Error "No project set. Run: gcloud config set project YOUR_PROJECT_ID"; exit 1 }
gcloud services enable run.googleapis.com aiplatform.googleapis.com cloudbuild.googleapis.com
$vars = "GOOGLE_GENAI_USE_VERTEXAI=true,GOOGLE_CLOUD_PROJECT=$project,GOOGLE_CLOUD_LOCATION=global,GEMINI_MODEL=$Model"
# Optional Supabase sign-in: set these in your shell first (anon/public key only).
if ($env:SUPABASE_URL -and $env:SUPABASE_ANON_KEY) { $vars += ",SUPABASE_URL=$($env:SUPABASE_URL),SUPABASE_ANON_KEY=$($env:SUPABASE_ANON_KEY)" }
gcloud run deploy usefirst --source . --region $Region --allow-unauthenticated --set-env-vars $vars
