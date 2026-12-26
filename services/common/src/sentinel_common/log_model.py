"""What training, import, evaluation and the log scorer must agree on about the log model.

It lives here because the scorer image has no sentinel-ml (that pulls in torch).
"""

# Rows per run of the log model. DistilBERT needs about 33 MB per 128-token row, so a few hundred at
# once do not fit in memory. int8 ranges depend on the batch, so everyone uses the same size.
BATCH_ROWS = 16
