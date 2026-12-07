# 店铺独立产品迁移

每个产品通过 `shop_id` 归属于一个店铺。产品名称只在店铺内唯一；
属性、商品名、规格匹配规则、常用规格和背脊规则继续保存在产品记录上。
`product_shops` 保留用于现有订单查询，但每个产品只允许一条所属店铺关联。

## 接口与前端

- 创建：`POST /api/v1/products`，提交 `shop_id` 和原有产品属性。
- 产品默认页数使用 `page_count`，共用页数选项使用 `page_count_options`；没有常用规格也能保存。
  PATCH 不传这两项时保留原值，`page_count: null` 清空默认页数，`page_count_options: []` 清空选项。
- 编辑：`PATCH /api/v1/products/{id}`，只编辑该店铺的产品；不能更换所属店铺。
- 列表：`GET /api/v1/products?shop_id=1`，返回该店铺独立的产品。
- 同店铺产品不能重名；不同店铺可以重名。有模板的产品不能直接删除。
- 模板创建继续提交 `shop_id`、该店铺的 `product_id`。跨店铺字体布局同步仍是复制图层。
- 前端导航：模板库 → 店铺 → 产品，产品下进入属性配置或模板编辑。

## 本地演练

使用 `python run_backend.py --env dev` 连接本地 `3307/dcjt_local_clone`。
执行迁移前停止本地后端写入，并用 mysqldump 完整备份本地库。

```powershell
.\.venv\Scripts\python.exe -m scripts.migrate_shop_products --env dev
.\.venv\Scripts\python.exe -m scripts.migrate_shop_products --env dev --apply --backup-file D:/db-backups/dcjt_local_before_shop_products_20261020.sql --report D:/db-backups/shop-products-migration-20261020.json
.\.venv\Scripts\python.exe -m scripts.migrate_product_page_settings --env dev --apply --backup-file D:/db-backups/dcjt_local_before_page_settings_20261020.sql --report D:/db-backups/product-page-settings-migration-20261020.json
```

不传 `--apply` 仅检查归属并输出拆分数量。脚本不在服务启动时运行。
迁移复制共享产品的全部字段和商品名，保留每个原产品的一条 ID，再为其他店铺新增记录。
只有四类模板表的 `product_id` 被重映射，模板、规格和图层均不重建。
`product_shop_migration_map` 保存旧产品＋店铺到新产品的对应关系。

执行前后对所有保留表的完整记录计算摘要；模板表摘要只排除允许修改的 `product_id`。
产品属性和商品名逐项核对，失败时回滚数据事务。MySQL 的结构修改有隐式提交，
因此仍须保存完整备份；不要将 DDL 当成可以随数据事务一起回滚的操作。
脚本可重复执行，不会重复拆分已经归属单店铺的产品。

## 上线顺序

1. 保留线上完整 SQL 备份及当时的前后端代码版本。
2. 停止后端、邮件监听和其他数据库写入，核对迁移计划。
3. 在服务器依次运行 `scripts.migrate_shop_products`、`scripts.migrate_product_page_settings`，
   使用 `--env prod --apply`，传入这次线上备份的路径及报告路径。
4. 检查报告的摘要和映射，再部署配套前后端并启动服务。
5. 核对各店铺产品、旧模板、订单查询、匹配和渲染结果后恢复业务。

不能把本地测试库整库覆盖线上。线上迁移在执行时读取最新数据，保留演练期间新增的订单和模板。
回退必须同时考虑数据库、代码及恢复后新增数据；有新写入时不要直接覆盖恢复旧备份。
