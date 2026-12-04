# 光学棱镜毛坯跨语采购检索运行与验收手册

## 1. 本地直接运行（零装包）

```bash
PYTHONPATH=src python3 -m opticglass init-db --force
PYTHONPATH=src python3 -m opticglass status
PYTHONPATH=src python3 -m opticglass search-blanks --query "N-BK7 棱镜 无铅" --at "2026-12-02T10:00:00Z"
PYTHONPATH=src python3 -m opticglass substitute-blanks --query "N-BK7 棱镜 无铅" --zone 冕牌系 \
  --nd 1.5168 --vd 64.17 --nd-tol 0.001 --vd-tol 0.8 --limit 3
PYTHONPATH=src python3 -m opticglass demo-dirty
```

## 2. 本地测试验证

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
pytest -q
```

## 3. 容器化启动与重启持久化检查

```bash
docker compose up -d --build
curl -s http://127.0.0.1:18254/healthz
curl -s http://127.0.0.1:18254/routes
docker compose restart
curl -s http://127.0.0.1:18254/api/v1/editions
docker compose down -v --remove-orphans
```

## 4. 常见问题排查

- **409 冲突（目录发布或回滚失败）**：先请求 `GET /api/v1/editions` 获取最新 `catalog` 世代号，再填入 `expected_generation`。
- **409 陈旧回执（反馈被拒）**：词典、目录、禁售约束或遥测读数之一发生过更新，需重新调用 `/api/v1/blanks` 获取新回执。
- **409 回执料号已下架（`OPT_RECEIPT_ITEM_DELISTED`）**：回执入选料号已从主目录下架，旧回执不可继续询价，需重新调用 `/api/v1/substitutes` 或 `/api/v1/blanks` 签发新回执。
- **替代清单不可直接询价**：`non_quotable` 中跨谱系料缺折射率/阿贝数（补全 `extra_meta.nd`/`vd`）或光学偏差超询盘允差（放宽 `nd_tol`/`vd_tol` 或更换询盘基准）。
- **SQLite 路径覆盖**：通过环境变量 `OPTICGLASS_DB_PATH` 或命令行 `--db` 指定独立数据文件路径。
