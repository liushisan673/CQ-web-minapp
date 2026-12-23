# cangqing_product.runtime.services — 组件服务入口与健康检查（M1 部署底座）
#
# 设计依据：§1.1 容器拓扑——gateway / kernel / channel / connector 四个应用容器
# + postgres / qdrant。docker 不可用环境（本云端沙箱）按任务 4 降级为直接进程：
#   python -m cangqing_product.runtime.services gateway   # 8000
#   python -m cangqing_product.runtime.services kernel    # 8001
#   python -m cangqing_product.runtime.services channel   # 8002
#   python -m cangqing_product.runtime.services connector # 8003
# compose 与进程两种形态共用同一入口，上层接口不变。
