#!/bin/bash
# s23 只跑 XGBoost 第四模型族（driver 端原生 API），结果落 compare_xgb，另行合并
cd /home/hadoop/cg_v10 || exit 1
export PYSPARK_PYTHON=/opt/miniconda3/envs/bigdata/bin/python
export PYSPARK_DRIVER_PYTHON=/opt/miniconda3/envs/bigdata/bin/python
if [ ! -f cropguard.zip ]; then zip -qr cropguard.zip cropguard; fi
/opt/spark/bin/spark-submit \
  --master spark://192.168.88.201:7077 \
  --deploy-mode client \
  --driver-memory 3g --executor-memory 2g \
  --py-files /home/hadoop/cg_v10/cropguard.zip \
  --conf spark.sql.shuffle.partitions=8 \
  --conf spark.sql.execution.arrow.pyspark.enabled=false \
  scripts/v10/s23_model_compare.py \
  --train hdfs:///cropguard/forecast/train_table \
  --out hdfs:///cropguard/models/compare_xgb \
  --models xgb --skip-ablations
