# Deploy GradMatch on Streamlit Community Cloud

Use repository `nathan-sie/GradMatch`, branch `main`, entry point `app.py`, and Python 3.12. Use the repository's dependency files and set the app's visibility to public. [Live app](https://gradmatch-nathan-sie.streamlit.app/) · [Streamlit deployment guide](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy).

## Optional AI-assisted ranking

The app can screen programs with catalog rules without API credentials. To enable DeepSeek, enter the following values in Streamlit Cloud Secrets. [Secrets management](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/secrets-management).

```toml
MODEL_PROVIDER = "deepseek"
DEEPSEEK_MODEL_NAME = "deepseek-flash"
DEEPSEEK_API_KEY = "<your DeepSeek API key>"
MODEL_ENABLED = "true"
```

The [example Secrets file](../.streamlit/secrets.example.toml) lists the environment variables. Store actual credentials in Streamlit Secrets. Each applicant chooses whether to enable **AI-assisted ranking (paid)** in their session.

## Check the deployment

Open the public app in a signed-out browser. Select **Try a sample profile**, generate a shortlist, and use **Ask about this program** to ask for tuition. Follow up by asking about the deadline. The reply should keep the same program context and show the relevant source when available.

The app builds its read-only SQLite cache from the bundled public catalog. Applicant profiles and messages belong to the active browser connection, and a new connection starts a new session.
