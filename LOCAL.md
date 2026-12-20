# Run a local model

Download a current [llama.cpp release](https://github.com/ggml-org/llama.cpp/releases) and obtain an instruction-tuned text GGUF from a source you trust. Choose a model with a chat template that accepts system and user messages. A small non-reasoning Qwen2.5 Instruct model is suitable for trying the sample request.

Start the server with an existing model file. On Windows, run `llama-server.exe` if needed.

```text
llama-server --model /path/to/model.gguf --host 127.0.0.1 --port 8080 --ctx-size 8192 --parallel 1 --no-context-shift --cors-origins localhost --no-cors-credentials --no-ui
```

Keep the server bound to the named loopback address and use the same loaded model for the session. Build b13368 supports the loopback CORS settings in this command. Set the context large enough for the measured input plus 1,800 output tokens. Large snapshots may need a larger context and budget. The local provider connects directly to this address and sends no credentials. It uses the model's chat template and tokenizer, then passes the same token IDs to the bounded completion request. The provider reports prompt and output usage in the same format as the hosted provider. [llama.cpp server API](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)

The model can return an empty object when it lacks evidence. OSS Sweep still validates candidate edits against the supplied source. The token ledger charges actual measured usage on a complete or incomplete generation. A missing or inconsistent usage report keeps the full reservation.

To exercise the real server with the synthetic sample, set `SWEEP_HOME_LOCAL_SMOKE=1` in your shell and run:

```text
python -m unittest tests.test_local.LocalSmokeTests -v
```
