#!/bin/sh
# 集群推理服务启动脚本（§6.1）。只依赖 /opt/spark 自带 pyspark 与 venv_forecast。
set -eu

VINC=/home/hadoop/venv_forecast/bin/python
SPARK_HOME=/opt/spark

export PYTHONNOUSERSITE=1
export PYSPARK_PYTHON="$VINC"
export PYSPARK_DRIVER_PYTHON="$VINC"
export PYTHONPATH="$SPARK_HOME/python:$SPARK_HOME/python/lib/py4j-0.10.9.7-src.zip:$SPARK_HOME/python/lib/pyspark.zip"
export CROPGUARD_MODELS="${CROPGUARD_MODELS:-hdfs:///cropguard/models/risk}"
export CROPGUARD_INFER_PORT="${CROPGUARD_INFER_PORT:-8010}"

cd /home/hadoop/forecast_v10
exec "$VINC" deploy/cluster_infer.py
