from __future__ import annotations

from copy import deepcopy
from pathlib import Path as FilePath
from typing import Any, Callable
import logging
import tempfile
from uuid import uuid4

try:
    import pymysql
    MYSQL_INTEGRITY_ERROR = pymysql.IntegrityError
    MYSQL_OPERATIONAL_ERROR = pymysql.OperationalError
except ImportError:  # pragma: no cover - dependency error is reported at startup
    MYSQL_INTEGRITY_ERROR = ()
    MYSQL_OPERATIONAL_ERROR = ()

from fastapi import APIRouter, File, Form, HTTPException, Path, Query, UploadFile, status
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from backend.context import catalog_repository, file_storage_service
from backend.responses import api_success
from backend.schemas import (
    FontCreate,
    FontUpdate,
    ProductCreate,
    ProductUpdate,
    ShopCreate,
    ShopUpdate,
    SizeTemplateCreateV2,
    SizeTemplateUpdateV2,
    SizeTemplateLayerRulesSync,
    SizeOptionLayersReplace,
)


router = APIRouter(tags=["店铺与模板"])

FONT_SUFFIXES = {".ttf", ".otf", ".ttc", ".woff", ".woff2", ".fon"}
MAX_FONT_BYTES = 50 * 1024 * 1024
MAX_FONT_BATCH_FILES = 100
logger = logging.getLogger(__name__)


def payload_dict(payload: BaseModel):
    return payload.model_dump(exclude_unset=True)


def public_size_template_payload(value: Any):
    """Return the redesigned size-template contract without legacy storage fields."""
    if isinstance(value, list):
        return [
            public_size_template_payload(item)
            for item in value
        ]
    if not isinstance(value, dict):
        return value
    data = deepcopy(value)
    if "items" in data and isinstance(data["items"], list):
        data["items"] = [
            public_size_template_payload(item)
            for item in data["items"]
        ]
        return data
    if "size_template" in data and isinstance(data["size_template"], dict):
        data["size_template"] = public_size_template_payload(data["size_template"])
        return data
    if "id" not in data or "shop_id" not in data:
        return data
    keys = (
        "id",
        "shop_id",
        "shop",
        "shop_name",
        "product_id",
        "name",
        "template_name",
        "preview_image",
        "background_color",
        "paper_thickness_mm",
        "min_spine_width",
        "max_spine_width",
        "spine_width_basis",
        "product_spine_width_formula",
        "product_spine_width_page_rules",
        "cover_safe_distance",
        "spine_safe_distance",
        "back_cover_safe_distance",
        "selected_size_option_id",
        "selected_font_layout_id",
        "display_unit",
        "page_count",
        "page_count_options",
        "size_options",
        "size_template_info",
        "created_at",
        "updated_at",
    )
    return {
        key: deepcopy(data.get(key))
        for key in keys
    }


async def repo_call(func: Callable[..., Any], *args):
    try:
        return await run_in_threadpool(func, *args)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except MYSQL_INTEGRITY_ERROR as exc:
        if "products.name" in str(exc) or "uq_products_shop_name" in str(exc):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="当前店铺内已存在同名产品，请修改名称或编辑已有产品",
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"数据唯一性或关联约束冲突：{exc}",
        ) from exc
    except MYSQL_OPERATIONAL_ERROR as exc:
        detail = str(exc)
        if "1290" in detail or "LOCK_WRITE" in detail:
            detail = (
                "数据库当前处于只读锁定状态，暂时无法保存数据；"
                "请在 RDS 控制台解除 LOCK_WRITE 后重试"
            )
        else:
            detail = f"数据库暂时不可写，请稍后重试：{detail}"
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=detail,
        ) from exc


@router.get("/shops", include_in_schema=False)
@router.get(
    "/shops/",
    summary="查询店铺列表",
    description=(
        "分页查询店铺，可按店铺 ID 精确查询或按店铺标识、店铺名搜索。"
        "返回 product_count、order_count、size_template_count、font_template_count，"
        "以及按订单状态统计的 new_order_count(0 新订单)、confirmation_count(1 确认中)、"
        "pending_production_count(2 待生产)、in_production_count(3 生产中)、"
        "pending_shipment_count(4 待发货)、completed_order_count(5 已完成)。"
    ),
)
async def list_shops(
    shop_id: int | None = Query(default=None, description="按店铺 ID 精确查询"),
    limit: int = Query(default=50, ge=1, le=500, description="每页返回的店铺数量"),
    offset: int = Query(default=0, ge=0, description="跳过的店铺数量"),
    search: str | None = Query(
        default=None,
        description="按店铺唯一标识或店铺名模糊搜索",
    ),
):
    if shop_id is not None:
        result = await repo_call(catalog_repository.get_shop, shop_id)
        return api_success(result, message="店铺查询成功")
    result = await repo_call(catalog_repository.list_shops, limit, offset, search)
    return api_success(result, message="店铺查询成功")


@router.post(
    "/shops",
    status_code=status.HTTP_201_CREATED,
    summary="创建店铺",
    description=(
        "创建一个店铺，可通过 products 商品名数组同时建立商品关联，"
        "并通过 wecom_robot_webhook_url 配置该店铺的企业微信机器人。"
    ),
)
async def create_shop(payload: ShopCreate):
    result = await repo_call(catalog_repository.create_shop, payload_dict(payload))
    return api_success(result, message="店铺创建成功", status_code=201)


@router.get(
    "/shops/{shop_id}",
    summary="查询店铺详情",
    description=(
        "根据店铺 ID 查询单个店铺的详细信息，包含各订单状态数量字段："
        "new_order_count、confirmation_count、pending_production_count、"
        "in_production_count、pending_shipment_count、completed_order_count。"
    ),
)
async def get_shop(shop_id: int = Path(description="店铺 ID")):
    result = await repo_call(catalog_repository.get_shop, shop_id)
    return api_success(result, message="店铺查询成功")


@router.post(
    "/fonts/upload",
    status_code=status.HTTP_201_CREATED,
    summary="上传字体",
    description=(
        "使用 files 字段重复提交可一次上传最多 100 个字体，每个字体以完整文件名（含扩展名）作为名称。"
        "批量返回 items、total、success_count、failed_count、errors；errors 含从 0 开始的 index、filename、message、status_code。"
        "各文件独立处理，部分失败时返回 200 并保留成功记录。"
        "兼容原 file 单文件字段及自定义名称，单文件调用仍返回单条记录。"
        "文件保存至 OSS 的 font_repository 目录，file_path 保存 OSS 地址。"
    ),
    responses={200: {"description": "批量上传含失败项，请检查 data.errors"}},
)
async def upload_font(
    file: UploadFile | None = File(default=None, description="兼容单文件上传"),
    files: list[UploadFile] | None = File(default=None, description="批量字体文件，最多 100 个；名称取各文件名"),
    font_name: str | None = Form(default=None, description="字体名称；默认取文件名"),
    font_family: str | None = Form(default=None, description="字体族；默认与字体名称相同"),
    post_script_name: str | None = Form(default=None, description="PostScript 字体名称"),
    enabled: bool = Form(default=True, description="字体是否启用"),
):
    uploads = ([file] if file is not None else []) + (files or [])
    try:
        if file is not None and files:
            raise HTTPException(status_code=400, detail="file 和 files 不能同时提交")
        if not uploads:
            raise HTTPException(status_code=400, detail="请选择字体文件")
        if len(uploads) > MAX_FONT_BATCH_FILES:
            raise HTTPException(status_code=400, detail="一次最多上传 100 个字体文件")
        if file is not None:
            result = await _upload_font_file(
                file, font_name, font_family, post_script_name, enabled
            )
            return api_success(result, message="字体上传成功", status_code=201)

        items = []
        errors = []
        for index, upload in enumerate(uploads):
            try:
                # Batch names and families belong to each individual file.
                items.append(await _upload_font_file(upload, enabled=enabled))
            except HTTPException as exc:
                errors.append({
                    "index": index,
                    "filename": _font_upload_filename(upload),
                    "message": str(exc.detail),
                    "status_code": exc.status_code,
                })
            except Exception:
                logger.exception("Font batch upload failed: %s", upload.filename)
                errors.append({
                    "index": index,
                    "filename": _font_upload_filename(upload),
                    "message": "字体上传失败，请稍后重试",
                    "status_code": 500,
                })
        return api_success(
            {
                "items": items,
                "total": len(uploads),
                "success_count": len(items),
                "failed_count": len(errors),
                "errors": errors,
            },
            message=f"字体上传完成：成功 {len(items)} 个，失败 {len(errors)} 个",
            status_code=200 if errors else 201,
        )
    finally:
        for upload in uploads:
            await upload.close()


def _font_upload_filename(file: UploadFile) -> str:
    return FilePath((file.filename or "").replace("\\", "/")).name.strip()


async def _upload_font_file(
    file: UploadFile,
    font_name: str | None = None,
    font_family: str | None = None,
    post_script_name: str | None = None,
    enabled: bool = True,
):
    filename = _font_upload_filename(file)
    suffix = FilePath(filename).suffix.lower()
    if not filename or suffix not in FONT_SUFFIXES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="字体文件只支持 TTF、OTF、TTC、WOFF、WOFF2 或 FON",
        )
    resolved_name = str(font_name or filename).strip()
    resolved_family = str(font_family or resolved_name).strip()
    if not resolved_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="字体名称不能为空",
        )
    content = await file.read(MAX_FONT_BYTES + 1)
    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="字体文件不能为空",
        )
    if len(content) > MAX_FONT_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="字体文件不能超过 50MB",
        )

    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix="font-upload-",
            suffix=suffix,
            delete=False,
        ) as temporary_file:
            temporary_file.write(content)
            temporary_path = FilePath(temporary_file.name)
        # A rejected duplicate must never overwrite an existing font in OSS.
        object_key = f"font_repository/{uuid4().hex}/{filename}"
        uploaded = await run_in_threadpool(
            file_storage_service.upload_file,
            temporary_path,
            object_key,
        )
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)

    if not uploaded.get("ok") or not uploaded.get("url"):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "字体上传 OSS 失败："
                f"{uploaded.get('error') or uploaded.get('status') or '未知错误'}"
            ),
        )
    result = await repo_call(
        catalog_repository.create_font,
        {
            "font_name": resolved_name,
            "font_family": resolved_family,
            "post_script_name": str(post_script_name or "").strip(),
            "file_path": uploaded["url"],
            "source": "",
            "enabled": enabled,
            "metadata": {},
        },
    )
    result["object_key"] = object_key
    return result


@router.patch(
    "/shops/{shop_id}",
    summary="更新店铺",
    description=(
        "根据店铺 ID 更新店铺信息；传入 products 时会替换店铺的全部商品关联；"
        "传入 wecom_robot_webhook_url 可设置或清除该店铺的企业微信机器人。"
    ),
)
async def update_shop(
    payload: ShopUpdate,
    shop_id: int = Path(description="店铺 ID"),
):
    result = await repo_call(
        catalog_repository.update_shop,
        shop_id,
        payload_dict(payload),
    )
    return api_success(result, message="店铺更新成功")


@router.delete(
    "/shops/{shop_id}",
    summary="删除店铺",
    description="根据店铺 ID 删除店铺；存在关联数据时将返回约束冲突。",
)
async def delete_shop(shop_id: int = Path(description="店铺 ID")):
    result = await repo_call(catalog_repository.delete_shop, shop_id)
    return api_success(result, message="店铺删除成功")


@router.get(
    "/products",
    summary="查询产品分类",
    description="按产品分类查询关联店铺、product_names 商品名、常用规格值、背脊模式和尺寸模板。",
)
async def list_products(
    limit: int = Query(default=50, ge=1, le=500, description="每页返回的产品分类数量"),
    offset: int = Query(default=0, ge=0, description="跳过的产品分类数量"),
    search: str | None = Query(default=None, description="按产品分类名称搜索"),
    shop_id: int | None = Query(default=None, gt=0, description="按关联店铺 ID 筛选"),
):
    result = await repo_call(catalog_repository.list_products, limit, offset, search, shop_id)
    return api_success(result, message="产品分类查询成功")


@router.post("/products", status_code=status.HTTP_201_CREATED, summary="创建店铺产品", description="通过 shop_id 指定唯一所属店铺；不同店铺可以创建同名产品，属性独立保存。product_names、specifications、常用规格、背脊规则和安全距离只影响当前产品。")
async def create_product(payload: ProductCreate):
    result = await repo_call(catalog_repository.create_product, payload_dict(payload))
    return api_success(result, message="产品分类创建成功", status_code=201)


@router.get("/products/{product_id}", summary="查询店铺产品详情", description="查询产品的唯一所属店铺 shop_id、属性、商品名、常用规格、背脊规则和尺寸模板。")
async def get_product(product_id: int = Path(description="产品分类 ID")):
    result = await repo_call(catalog_repository.get_product, product_id)
    return api_success(result, message="产品分类查询成功")


@router.patch("/products/{product_id}", summary="更新店铺产品属性", description="只更新当前店铺产品的属性，不允许更换所属店铺。背脊模式可随时修改；page_count 和 page_count_options 独立于常用规格保存，未提交则保留；page_count=null 清空默认页数，page_count_options=[] 清空页数选项。")
async def update_product(payload: ProductUpdate, product_id: int = Path(description="产品分类 ID")):
    result = await repo_call(catalog_repository.update_product, product_id, payload_dict(payload))
    return api_success(result, message="产品分类更新成功")


@router.delete("/products/{product_id}", summary="删除店铺产品", description="删除当前店铺产品及其商品名、店铺关联；存在模板时拒绝删除。")
async def delete_product(product_id: int = Path(description="产品分类 ID")):
    result = await repo_call(catalog_repository.delete_product, product_id)
    return api_success(result, message="产品分类删除成功")


@router.get(
    "/size-templates",
    summary="查询尺寸模板列表",
    description="按产品分类查询尺寸模板，也兼容按店铺和订单商品名筛选。",
)
async def list_size_templates(
    limit: int = Query(default=50, ge=1, le=500, description="每页返回的尺寸模板数量"),
    offset: int = Query(default=0, ge=0, description="跳过的尺寸模板数量"),
    shop_id: int | None = Query(default=None, description="按所属店铺 ID 筛选"),
    product_name: str | None = Query(
        default=None,
        description="按关联的订单商品名筛选",
    ),
    product_id: int | None = Query(default=None, description="按产品分类 ID 筛选"),
):
    result = await repo_call(
        catalog_repository.list_size_templates,
        limit,
        offset,
        shop_id,
        product_name,
        product_id,
    )
    result = public_size_template_payload(result)
    return api_success(result, message="尺寸模板查询成功")


@router.post(
    "/size-templates",
    status_code=status.HTTP_201_CREATED,
    summary="创建尺寸模板",
    description=(
        "创建尺寸模板主记录；传入 size_options 时保存明确提交的初始规格，不传则规格为空；"
        "规格中的 layers 可作为规格自己的独立图层直接保存。安全距离包含 top、right、bottom、left 四个值。"
    ),
)
async def create_size_template(payload: SizeTemplateCreateV2):
    result = await repo_call(
        catalog_repository.create_size_template,
        payload_dict(payload),
    )
    result = public_size_template_payload(result)
    return api_success(result, message="尺寸模板创建成功", status_code=201)


@router.get("/size-template-spec-choices", summary="按店铺产品查询模板及规格名称")
async def list_spec_choices(shop_id: int = Query(gt=0), product_id: int = Query(gt=0)):
    return api_success(await repo_call(catalog_repository.list_spec_choices, shop_id, product_id))


@router.get(
    "/size-templates/{template_id}",
    summary="查询尺寸模板详情",
    description="根据尺寸模板 ID 查询尺寸数据、字体布局模板 ID 和摘要。",
)
async def get_size_template(template_id: int = Path(description="尺寸模板 ID"), size_option_id: str | None = None):
    result = await repo_call(
        catalog_repository.get_size_template_detail,
        template_id,
        size_option_id,
    )
    result = public_size_template_payload(result)
    return api_success(result, message="尺寸模板查询成功")


@router.patch(
    "/size-templates/{template_id}",
    summary="更新尺寸模板",
    description=(
        "根据尺寸模板 ID 更新模板及关联信息；背景色、背脊宽范围、背脊依据和三组安全距离使用顶层字段。"
        "size_options[].layers 可直接编辑规格图层；不传 layers 时保留已有规格图层。"
    ),
)
async def update_size_template(
    payload: SizeTemplateUpdateV2,
    template_id: int = Path(description="尺寸模板 ID"),
):
    result = await repo_call(
        catalog_repository.update_size_template,
        template_id,
        payload_dict(payload),
    )
    result = public_size_template_payload(result)
    return api_success(result, message="尺寸模板更新成功")


@router.put("/size-templates/{template_id}/option-layers", summary="替换单个规格的图层")
async def replace_size_option_layers(payload: SizeOptionLayersReplace, template_id: int = Path(gt=0)):
    result = await repo_call(
        catalog_repository.replace_size_option_layers, template_id, payload.size_option_id, payload.layers,
    )
    return api_success(result, message="规格图层已替换")


@router.post(
    "/size-templates/{template_id}/sync-layer-rules",
    summary="同步规格图层规则",
    description=(
        "在同一尺寸模板内递归按唯一且类型一致的图层 ID 同步 rules，其他图层字段保持原值。"
        "layer_rules 可提交刚填写的规则，同时仅保存来源图层的 rules；"
        "省略时同步来源已保存的全部非空规则。空规则、缺失或重复 ID、类型不一致均跳过并返回明细。"
    ),
)
async def sync_size_template_layer_rules(
    payload: SizeTemplateLayerRulesSync,
    template_id: int = Path(gt=0, description="尺寸模板 ID"),
):
    result = await repo_call(
        catalog_repository.sync_size_template_layer_rules, template_id, payload_dict(payload),
    )
    return api_success(result, message=(
        f"已同步 {result['synced_count']} 处图层规则，"
        f"更新 {result['updated_count']} 处，跳过 {result['skipped_count']} 项"
    ))


@router.delete(
    "/size-templates/{template_id}",
    summary="删除尺寸模板",
    description="根据尺寸模板 ID 删除模板及其关联记录。",
)
async def delete_size_template(template_id: int = Path(description="尺寸模板 ID")):
    result = await repo_call(catalog_repository.delete_size_template, template_id)
    return api_success(result, message="尺寸模板删除成功")


@router.get(
    "/fonts",
    summary="查询字体库列表",
    description="分页查询字体库，可按启用状态及 font_name、font_preferred、font_en、font_all_name 不区分大小写模糊搜索。",
)
async def list_fonts(
    limit: int = Query(default=100, ge=1, le=1000, description="每页返回的字体数量"),
    offset: int = Query(default=0, ge=0, description="跳过的字体数量"),
    enabled: bool | None = Query(default=None, description="按字体是否启用筛选"),
    search: str | None = Query(
        default=None,
        description="按 font_name、font_preferred、font_en 或 font_all_name 不区分大小写模糊搜索",
    ),
):
    result = await repo_call(
        catalog_repository.list_fonts,
        limit,
        offset,
        enabled,
        search,
    )
    total = int(result["total"])
    return api_success(
        result,
        message="字体库查询成功",
        pagination={
            "total": total,
            "limit": limit,
            "offset": offset,
            "page": offset // limit + 1,
            "total_pages": (total + limit - 1) // limit,
        },
    )


@router.post(
    "/fonts",
    status_code=status.HTTP_201_CREATED,
    summary="创建字体",
    description="向字体库新增字体文件及其来源、启用状态和扩展信息。",
)
async def create_font(payload: FontCreate):
    result = await repo_call(catalog_repository.create_font, payload_dict(payload))
    return api_success(result, message="字体创建成功", status_code=201)


@router.get(
    "/fonts/{font_id}",
    summary="查询字体详情",
    description="根据字体 ID 查询字体库中的单个字体。",
)
async def get_font(font_id: int = Path(description="字体 ID")):
    result = await repo_call(catalog_repository.get_font, font_id)
    return api_success(result, message="字体查询成功")


@router.patch(
    "/fonts/{font_id}",
    summary="更新字体",
    description=(
        "根据字体 ID 编辑字体名称、字体族、OSS 文件地址或启用状态；"
        "只修改请求体中提供的字段。"
    ),
)
async def update_font(
    payload: FontUpdate,
    font_id: int = Path(description="字体 ID"),
):
    result = await repo_call(
        catalog_repository.update_font,
        font_id,
        payload_dict(payload),
    )
    return api_success(result, message="字体更新成功")


@router.delete(
    "/fonts/{font_id}",
    summary="删除字体",
    description="根据字体 ID 删除字体；仍被字体模板引用时将返回约束冲突。",
)
async def delete_font(font_id: int = Path(description="字体 ID")):
    result = await repo_call(catalog_repository.delete_font, font_id)
    return api_success(result, message="字体删除成功")
