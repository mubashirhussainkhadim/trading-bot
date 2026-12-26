from setuptools import setup, find_packages

setup(
    name="trading_bot",
    version="1.0.0",
    packages=find_packages(),
    install_requires=[
        "python-binance",
        "pandas",
        "numpy",
        "ta",
        "python-dotenv",
        "python-telegram-bot",
        "fastapi",
        "uvicorn[standard]",
        "google-genai",
        "ollama",
        "requests",
        "xgboost",
        "scikit-learn",
        "joblib",
        "httpx",
        "certifi",
    ],
)
