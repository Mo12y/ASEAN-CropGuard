# ASEAN-CropGuard

基于 Spark 的东盟热带农作物病虫害识别与智能预警系统基础框架代码。

## 技术栈

- Python / FastAPI / SQLite
- PyTorch ResNet18（图像识别）
- scikit-learn 梯度提升树（未来风险预测）
- Apache Spark（批量数据处理）
- 原生 JavaScript + ECharts（前端）

## 目录

```text
cropguard/          在线识别、严重度、预测、预警与页面/API
cropguard/early2/   诊断与预警主链路
cropguard/static/   前端页面与静态资源
spark/              Spark 批处理作业
training/           模型训练与导出脚本
deploy/             集群推理与部署脚本
scripts/            启动、停止与运维脚本
data_v9/            少量运行参数与日历表
data_v10/           病害参数与阈值表
```

## 运行

1. 安装依赖：

```bash
python -m pip install -r requirements.txt
```

2. 准备运行数据与模型文件（仓库不包含大文件）：

- `data_v9/app.db`
- `models_v9/unified_v2/`
- `models_v10/forecast/`

3. 启动服务：

```bash
python -m uvicorn cropguard.early2.server:app --host 0.0.0.0 --port 8020
```

Windows 下也可以使用 `start-all.cmd`。

## 说明

本仓库只保留系统基础代码和少量参数表，不包含数据集、模型权重、运行日志、测试报告与论文材料。模型与数据路径可在 `config.yaml` 中调整。
