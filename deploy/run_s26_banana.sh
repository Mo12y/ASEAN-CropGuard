#!/bin/bash
# s26 香蕉状态动力学子模型（无气象项）
cd /home/hadoop/cg_v10 || exit 1
export PYSPARK_PYTHON=/opt/miniconda3/envs/bigdata/bin/python
export PYSPARK_DRIVER_PYTHON=/opt/miniconda3/envs/bigdata/bin/python
/opt/spark/bin/spark-submit \
  --master spark://192.168.88.201:7077 \
  --deploy-mode client \
  --driver-memory 1g --executor-memory 1000m \
  --conf spark.sql.shuffle.partitions=8 \
  --conf spark.sql.execution.arrow.pyspark.enabled=false \
  scripts/v10/s26_banana_dynamics.py \
  --trajectory hdfs:///cropguard/forecast/trajectory \
  --labels hdfs:///cropguard/forecast/labels \
  --out hdfs:///cropguard/models/compare
