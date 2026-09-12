# Smolagents Learning Project

This project uses Qwen3 running locally through Ollama, so the language model runs on my computer.

## What I learned

- `CodeAgent` lets an AI agent plan steps and use Python tools.
- `read_file` lets the agent read local text files.
- `read_qr_code` lets the agent decode a QR code from a local image.
- `DuckDuckGoSearchTool` lets the agent search the web.
- `VisitWebpageTool` lets the agent open and read a webpage.
- Agent = AI + Tools.

## Run the project

Make sure Ollama is running and Qwen3 is installed. Then install the Python packages and run the agent:

```bash
pip install -r requirements.txt
python agent.py
```
