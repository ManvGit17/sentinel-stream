# Training on Kaggle

Two notebooks train the detection models. Only ONNX bundles come back to the repository.

| Notebook | Accelerator | Produces |
|---|---|---|
| `01_flows_train.ipynb` | None (CPU) | `flow-clf`, `flow-clf-holdout`, `flow-ae` |
| `02_logs_finetune.ipynb` | GPU T4 (CPU for the smoke run) | `log-clf` |

## 1. Build the upload folder

```powershell
make ml-prepare
```

```powershell
make kaggle-bundle
```

The result is `dist/kaggle/sentinelstream-ml.zip`, the one file to upload: the code,
`requirements-kaggle.txt`, the processed data and both notebooks. The same files are unpacked next to
it in `dist/kaggle/sentinelstream-ml/`; the notebooks to import are there.

## 2. Create the dataset (once)

1. Kaggle → Datasets → New Dataset. Upload `dist/kaggle/sentinelstream-ml.zip`. Kaggle unpacks it
   and keeps the folders; do not upload the loose files, because `flows` and `logs` use the same
   file names.
2. Title it exactly `sentinelstream-ml`.
3. Keep it **private**: it holds processed CIC-IDS2017 and BGL data.

## 3. Notebook settings (both)

- Import the notebook (New Notebook → File → Import Notebook).
- Add input → your `sentinelstream-ml` dataset.
- Settings → **Internet on**. It is needed for `pip` and the Hugging Face download, and Kaggle
  only allows it on a phone-verified account.

## 4. Run

1. **Flows.** `01_flows_train`, accelerator **None**, then "Save Version" → "Save & Run All".
2. **Logs, smoke run.** `02_logs_finetune`, accelerator **None**, "Run All". `DRY_RUN` is `"1"` by
   default. It checks the environment, versions and paths without queueing for a GPU.
3. **Logs, real run.** Same notebook: change the default in the first code cell to
   `os.environ.get("DRY_RUN", "0")`, set the accelerator to **GPU T4 x2** (one is used), then
   "Save & Run All". It runs in the background and its outputs persist. Do not pick the P100:
   Kaggle's CUDA 13 torch does not support it, and the first cell stops there.

If the first cell says Python is below 3.12, or `pip install` fails, stop and report the printed
versions. Do not edit the pins on Kaggle.

## 5. Resume an interrupted run

1. Add input → the output of the previous notebook version.
2. In the first code cell set `RESUME_FROM` to that input's folder under `/kaggle/input/`
   (the folder that contains `out/`).
3. Run again. Finished stages are skipped; DistilBERT and the autoencoder continue from their last
   epoch. A LightGBM stage that was cut off starts that stage again.

This only works if Kaggle kept the output of the interrupted version.

## 6. Bring the results home

From each finished version's Output tab download `sentinelstream-flows-<date>.zip` and
`sentinelstream-log-clf-<date>.zip` into `ml/artifacts/incoming/`. A zip is written only after
every parity check passed. A name containing `-dryrun` is a smoke run, not a model.

## How long it should take

Expectations, not measurements. The log fine-tune is small: 1,818 unique training messages for at
most 3 epochs, so minutes on a T4. Checking the ONNX files on 12,182 val messages then runs on the CPU
and prints nothing for a while; allow up to an hour or so in total. The flows notebook fits four
LightGBM models on about 1.1 million rows on a few CPU cores; expect an hour to a few hours.
