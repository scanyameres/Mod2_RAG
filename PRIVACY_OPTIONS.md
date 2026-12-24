# Privacy options: keeping the data in the EU or fully local

*Building Rules Assistant — discussion notes, 2 December 2026. Nothing described here is implemented yet.*

The app is a RAG chatbot (Streamlit, LangChain, LanceDB) that today uses OpenAI and Anthropic models through OpenRouter. If it is reused for another use case, the data may have to stay away from US companies: in the EU, or entirely on our own machines. This note lists where the data goes today, the options to change that, and what the app would need.

## Open source is not the same as private

What decides where the data goes is **who runs the model and where**, not who made it or under which licence.

- An open-weight model (Gemma, DeepSeek, Mistral, Llama, Qwen …) called through OpenRouter still sends the data to OpenRouter (US) and to whichever provider serves the model.
- A model from Google, a Chinese company or a US company that runs **on our own machine** sends nothing anywhere. Its origin then only matters for licence and trust, not for where the data goes.

## Where the data goes today

The model is only one of several places data leaves the app.

| Data | Goes to | Contains |
|---|---|---|
| Chat model | OpenRouter (US) → OpenAI / Anthropic (US) | Questions, project input, passages found, conversation history |
| Guard (safety check) | OpenRouter → OpenAI | Every question, start of the last answer |
| Embeddings | OpenRouter → OpenAI | Every search query, and **every document** when it is indexed |
| Hosting (Streamlit Community Cloud) | Snowflake (US) | Everything the app handles |
| History backup | GitHub (Microsoft, US) | Saved conversations of logged-in users |
| Search index (LanceDB) | Local disk | Already local |

In the current use case the documents are public building regulations, so the sensitive part is the project input and the conversations. In a use case with private documents, the embedding step would send every document out as well.

## The options, from least to most private

### 1. Keep OpenRouter, with privacy settings

OpenRouter can be asked to use only providers that keep no data and do not train on it, and to restrict which providers are used. Data still passes through US companies, so it stays under US law, including the CLOUD Act, which lets US authorities demand data held by US companies even in EU data centres. This lowers the risk; it does not keep the data in the EU.

### 2. A European provider, called directly (not through OpenRouter)

- **Mistral (France):** chat models and an embedding model, run in the EU.
- **Scaleway, OVHcloud (France), IONOS (Germany):** open-weight models (Mistral, Llama, Qwen, Gemma …) offered as an API.
- Most of them use the same request format as OpenAI, which the app already uses.
- The data stays with an EU company, under EU law. The models on offer change often; check the providers' current lists.
- **Avoid** "EU region" offers of US clouds (Azure, AWS, Google Cloud): the data is stored in the EU, but the company is still under US law.

### 3. Our own server in the EU

Rent a server with a graphics card (e.g. from Hetzner, OVH or Scaleway), run an open-weight model on it with vLLM or Ollama, and host the app on the same server. Nobody else sees the data. It needs some server administration, and a GPU server costs a monthly fee whether it is used or not.

### 4. Fully local

Everything on one computer:

- Ollama or LM Studio for the chat model and the guard.
- A local multilingual embedding model, e.g. bge-m3 or multilingual-e5 (the current documents are in Spanish and Catalan).
- LanceDB is already local.

No data leaves the machine, but answer quality and speed depend on the hardware. The app's agent has to use six tools correctly, cite its sources and write diagrams; that needs roughly a 14–32 billion-parameter model and a graphics card with 16–24 GB of memory. On a normal laptop processor one answer would take minutes. Streamlit Community Cloud has no graphics card, so this only works where we run the app ourselves.

## What the app would need

All model access goes through two small modules, so the change is contained.

- **`config.py`:** make the provider a setting (`openrouter`, `mistral`, `scaleway`, `local` …), each with its address and API key. Almost all of them use the OpenAI request format, so one generic path covers them all with a different address. Chat model, guard and embeddings take their provider from there, so one choice switches all three.
- **`embeddings.py`:** already uses the OpenAI request format; it only needs the provider's address.
- **`pricing.py`:** prices come from OpenRouter today. It would need a small price table per provider, or $0 for local models.
- **The search index:** a different embedding model means rebuilding the index; each provider choice needs its own index.
- **Elsewhere:** turn off the GitHub history backup (or point it at EU storage), and host the app ourselves instead of on Streamlit Community Cloud.

## Testing quality before building anything

The OpenRouter key in use allows 47 models (checked 2 December 2026). Two of them make a quick, cheap quality test possible before any of the work above:

- `mistralai/mistral-large-4-0`: from a European company, also available directly from Mistral in the EU.
- `google/gemma-4-31b-it`: open weights, the same model could run locally or on our own server.

If one of them answers the app's example questions well (correct tool use, citations, diagrams), the private setup can give good enough answers.

## Suggested direction

Build options 2 and 4 behind one setting: an EU provider such as Mistral for a hosted version, and Ollama for fully local work. For the local option, the next thing to know is the graphics card of the computer it would run on.
