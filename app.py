#!/usr/bin/env python3
"""
NOVANEST 比价助手
价格监控 Web App
"""

import os
import json
import sqlite3
import re
import time
from datetime import datetime
from typing import List, Optional
from contextlib import contextmanager

import requests
from bs4 import BeautifulSoup
from fastapi import FastAPI, HTTPException, UploadFile, File, Form
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from apscheduler.schedulers.background import BackgroundScheduler

# ==================== 配置 ====================
DB_PATH = os.path.join(os.path.dirname(__file__), "novanest.db")
SHOP_URL = "https://novanest-tech.com"
PRODUCTS_JSON = f"{SHOP_URL}/products.json"

app = FastAPI(title="NOVANEST 比价助手")

# 静态文件（如果需要）
os.makedirs("static", exist_ok=True)
app.mount("/static", StaticFiles(directory="static"), name="static")

# ==================== 数据库 ====================
def init_db():
    with get_db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shopify_id TEXT UNIQUE,
            title TEXT,
            handle TEXT,
            url TEXT,
            image TEXT,
            body_html TEXT,
            updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS variants (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER,
            shopify_variant_id TEXT UNIQUE,
            title TEXT,
            sku TEXT,
            price REAL,
            manual_price REAL,  -- 手动优惠后价格，优先使用
            stock TEXT,
            url TEXT,
            FOREIGN KEY(product_id) REFERENCES products(id)
        );
        CREATE TABLE IF NOT EXISTS competitors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            variant_id INTEGER,
            seller_name TEXT,
            url TEXT UNIQUE,
            last_price REAL,
            last_checked TEXT,
            is_confirmed INTEGER DEFAULT 0,
            notes TEXT,
            FOREIGN KEY(variant_id) REFERENCES variants(id)
        );
        CREATE TABLE IF NOT EXISTS price_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            competitor_id INTEGER,
            price REAL,
            checked_at TEXT,
            FOREIGN KEY(competitor_id) REFERENCES competitors(id)
        );
        """)

@contextmanager
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()

init_db()

# ==================== 工具函数 ====================
def extract_price_from_html(html: str) -> Optional[float]:
    """从页面提取价格，简单但实用"""
    soup = BeautifulSoup(html, "lxml")
    
    # 常见价格选择器
    selectors = [
        'meta[property="product:price:amount"]',
        'meta[itemprop="price"]',
        '[class*="price"]',
        '[id*="price"]',
        'span.price',
        '.product-price',
        '#price',
    ]
    for sel in selectors:
        el = soup.select_one(sel)
        if el:
            text = el.get("content") or el.get_text()
            m = re.search(r'\$?\s*([\d,]+\.?\d*)', text)
            if m:
                try:
                    return float(m.group(1).replace(",", ""))
                except:
                    pass
    
    # 全文正则
    prices = re.findall(r'\$\s*([\d,]+\.?\d*)', html)
    valid = []
    for p in prices:
        try:
            val = float(p.replace(",", ""))
            if 10 < val < 10000:  # 合理价格范围
                valid.append(val)
        except:
            pass
    if valid:
        return min(valid)  # 取最低作为当前售价
    return None

def fetch_url(url: str, timeout=15) -> Optional[str]:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    try:
        r = requests.get(url, headers=headers, timeout=timeout)
        if r.status_code == 200:
            return r.text
    except Exception as e:
        print(f"Fetch error {url}: {e}")
    return None

# ==================== 导入商品 ====================
def import_from_shopify():
    """从自己的 Shopify 站点导入/更新商品"""
    try:
        r = requests.get(PRODUCTS_JSON, timeout=20)
        data = r.json()
        products = data.get("products", [])
        imported = 0
        with get_db() as conn:
            for p in products:
                handle = p["handle"]
                url = f"{SHOP_URL}/products/{handle}"
                image = p["images"][0]["src"] if p.get("images") else ""
                conn.execute("""
                    INSERT INTO products (shopify_id, title, handle, url, image, body_html, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(shopify_id) DO UPDATE SET
                        title=excluded.title, handle=excluded.handle, url=excluded.url,
                        image=excluded.image, body_html=excluded.body_html, updated_at=excluded.updated_at
                """, (str(p["id"]), p["title"], handle, url, image, p.get("body_html", ""), datetime.now().isoformat()))
                
                cur = conn.execute("SELECT id FROM products WHERE shopify_id=?", (str(p["id"]),))
                product_id = cur.fetchone()["id"]
                
                for v in p.get("variants", []):
                    v_url = url  # 可进一步构造 ?variant=id
                    conn.execute("""
                        INSERT INTO variants (product_id, shopify_variant_id, title, sku, price, url)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(shopify_variant_id) DO UPDATE SET
                            title=excluded.title, sku=excluded.sku, price=excluded.price, url=excluded.url
                    """, (product_id, str(v["id"]), v.get("title", "Default"), v.get("sku") or "", float(v["price"]), v_url))
                imported += 1
        return {"success": True, "count": imported, "message": f"成功导入/更新 {imported} 个商品"}
    except Exception as e:
        return {"success": False, "message": str(e)}

# ==================== 监控竞品 ====================
def check_competitor_prices():
    """检查所有已确认的竞品链接价格"""
    with get_db() as conn:
        rows = conn.execute("SELECT id, url FROM competitors WHERE is_confirmed=1").fetchall()
    updated = 0
    for row in rows:
        html = fetch_url(row["url"])
        if html:
            price = extract_price_from_html(html)
            if price:
                with get_db() as conn:
                    conn.execute(
                        "UPDATE competitors SET last_price=?, last_checked=? WHERE id=?",
                        (price, datetime.now().isoformat(), row["id"])
                    )
                    conn.execute(
                        "INSERT INTO price_history (competitor_id, price, checked_at) VALUES (?, ?, ?)",
                        (row["id"], price, datetime.now().isoformat())
                    )
                updated += 1
        time.sleep(1)  # 礼貌延迟
    return updated

# 定时任务
scheduler = BackgroundScheduler()
scheduler.add_job(import_from_shopify, "interval", hours=6)
scheduler.add_job(check_competitor_prices, "interval", hours=4)
scheduler.start()

# ==================== API 模型 ====================
class CompetitorAdd(BaseModel):
    variant_id: int
    seller_name: str
    url: str
    notes: Optional[str] = ""

class ManualPrice(BaseModel):
    variant_id: int
    manual_price: float

# ==================== 路由 ====================
@app.get("/health")
async def health():
    return {"status": "ok", "service": "NOVANEST 比价助手"}

@app.get("/api/dashboard")
async def dashboard():
    """首页数据：哪些有更低价"""
    with get_db() as conn:
        # 获取所有变体 + 最低竞品价
        rows = conn.execute("""
            SELECT 
                v.id as variant_id,
                v.title as variant_title,
                v.sku,
                COALESCE(v.manual_price, v.price) as my_price,
                p.title as product_title,
                p.image,
                p.url as my_url,
                (SELECT MIN(c.last_price) FROM competitors c WHERE c.variant_id = v.id AND c.last_price IS NOT NULL) as min_comp_price,
                (SELECT c.seller_name FROM competitors c WHERE c.variant_id = v.id AND c.last_price IS NOT NULL ORDER BY c.last_price ASC LIMIT 1) as min_seller,
                (SELECT c.url FROM competitors c WHERE c.variant_id = v.id AND c.last_price IS NOT NULL ORDER BY c.last_price ASC LIMIT 1) as min_url
            FROM variants v
            JOIN products p ON v.product_id = p.id
            ORDER BY (COALESCE(v.manual_price, v.price) - COALESCE((SELECT MIN(c.last_price) FROM competitors c WHERE c.variant_id = v.id), 99999)) DESC
        """).fetchall()
    
    results = []
    for r in rows:
        my = r["my_price"]
        comp = r["min_comp_price"]
        diff = None
        status = "无数据"
        if comp is not None:
            diff = round(my - comp, 2)
            if diff > 0:
                status = "有更低价"
            elif diff < 0:
                status = "我更便宜"
            else:
                status = "持平"
        results.append({
            "variant_id": r["variant_id"],
            "product_title": r["product_title"],
            "variant_title": r["variant_title"] if r["variant_title"] != "Default Title" else "",
            "sku": r["sku"],
            "image": r["image"],
            "my_price": my,
            "my_url": r["my_url"],
            "min_comp_price": comp,
            "min_seller": r["min_seller"],
            "min_url": r["min_url"],
            "diff": diff,
            "status": status
        })
    
    # 统计
    total = len(results)
    cheaper_count = sum(1 for x in results if x["status"] == "有更低价")
    return {"items": results, "stats": {"total": total, "cheaper_count": cheaper_count}}

@app.post("/api/import")
async def api_import():
    return import_from_shopify()

@app.post("/api/check-prices")
async def api_check():
    n = check_competitor_prices()
    return {"updated": n}

@app.get("/api/products")
async def list_products():
    with get_db() as conn:
        rows = conn.execute("""
            SELECT p.*, 
                   (SELECT COUNT(*) FROM variants WHERE product_id=p.id) as variant_count
            FROM products p ORDER BY p.title
        """).fetchall()
    return [dict(r) for r in rows]

@app.get("/api/variants/{product_id}")
async def list_variants(product_id: int):
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM variants WHERE product_id=?", (product_id,)).fetchall()
    return [dict(r) for r in rows]

@app.post("/api/competitor")
async def add_competitor(data: CompetitorAdd):
    with get_db() as conn:
        try:
            conn.execute(
                "INSERT INTO competitors (variant_id, seller_name, url, is_confirmed, notes) VALUES (?, ?, ?, 1, ?)",
                (data.variant_id, data.seller_name, data.url, data.notes)
            )
            # 立即尝试抓一次价
            html = fetch_url(data.url)
            if html:
                price = extract_price_from_html(html)
                if price:
                    conn.execute("UPDATE competitors SET last_price=?, last_checked=? WHERE url=?",
                                 (price, datetime.now().isoformat(), data.url))
            return {"success": True}
        except sqlite3.IntegrityError:
            raise HTTPException(400, "该链接已存在")

@app.post("/api/manual-price")
async def set_manual_price(data: ManualPrice):
    with get_db() as conn:
        conn.execute("UPDATE variants SET manual_price=? WHERE id=?", (data.manual_price, data.variant_id))
    return {"success": True}

@app.post("/api/import-csv")
async def import_csv(file: UploadFile = File(...)):
    content = await file.read()
    text = content.decode("utf-8")
    # 简单 CSV: title,price,url 或 sku,price
    # 这里做基础处理，实际可扩展
    return {"message": "CSV 导入功能已预留，请使用粘贴链接或手动添加", "preview": text[:200]}

@app.get("/api/competitors/{variant_id}")
async def get_competitors(variant_id: int):
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM competitors WHERE variant_id=? ORDER BY last_price", (variant_id,)).fetchall()
    return [dict(r) for r in rows]

# ==================== 前端 HTML ====================
HTML_TEMPLATE = """
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>NOVANEST 比价助手</title>
<style>
* { box-sizing: border-box; }
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; margin: 0; background: #f5f7fa; color: #333; }
.header { background: #1a1a2e; color: white; padding: 16px 24px; display: flex; align-items: center; justify-content: space-between; }
.header h1 { margin: 0; font-size: 22px; font-weight: 600; }
.header .sub { font-size: 13px; opacity: 0.8; }
.container { max-width: 1200px; margin: 0 auto; padding: 20px; }
.stats { display: flex; gap: 16px; margin-bottom: 20px; }
.stat-card { background: white; border-radius: 12px; padding: 16px 20px; flex: 1; box-shadow: 0 2px 8px rgba(0,0,0,0.06); }
.stat-card .num { font-size: 28px; font-weight: 700; color: #e74c3c; }
.stat-card .label { font-size: 13px; color: #666; margin-top: 4px; }
.card { background: white; border-radius: 12px; padding: 16px; margin-bottom: 12px; box-shadow: 0 2px 8px rgba(0,0,0,0.06); display: flex; gap: 16px; align-items: center; }
.card img { width: 80px; height: 80px; object-fit: contain; border-radius: 8px; background: #f0f0f0; }
.card .info { flex: 1; }
.card .title { font-weight: 600; font-size: 16px; margin-bottom: 4px; }
.card .variant { color: #666; font-size: 13px; }
.price-row { display: flex; gap: 24px; margin-top: 8px; font-size: 14px; }
.my-price { color: #2c3e50; }
.comp-price { color: #e74c3c; font-weight: 600; }
.diff { background: #e74c3c; color: white; padding: 2px 8px; border-radius: 4px; font-size: 12px; }
.diff.good { background: #27ae60; }
.btn { background: #3498db; color: white; border: none; padding: 8px 16px; border-radius: 6px; cursor: pointer; font-size: 14px; }
.btn:hover { background: #2980b9; }
.btn-small { padding: 4px 10px; font-size: 12px; }
.tabs { display: flex; gap: 8px; margin-bottom: 16px; }
.tab { padding: 8px 16px; background: white; border-radius: 6px; cursor: pointer; border: 1px solid #ddd; }
.tab.active { background: #1a1a2e; color: white; border-color: #1a1a2e; }
.section { display: none; }
.section.active { display: block; }
.form-group { margin-bottom: 12px; }
.form-group label { display: block; margin-bottom: 4px; font-size: 14px; }
.form-group input, .form-group select { width: 100%; padding: 8px; border: 1px solid #ddd; border-radius: 6px; }
.alert { padding: 12px; background: #fff3cd; border-radius: 8px; margin-bottom: 16px; }
</style>
</head>
<body>
<div class="header">
  <div>
    <h1>NOVANEST 比价助手</h1>
    <div class="sub">EcoFlow 产品价格监控 · 美国市场</div>
  </div>
  <div>
    <button class="btn" onclick="importProducts()">同步我的商品</button>
    <button class="btn" onclick="checkPrices()" style="margin-left:8px">立即检查竞品价格</button>
  </div>
</div>

<div class="container">
  <div class="stats" id="stats">
    <div class="stat-card"><div class="num" id="total">-</div><div class="label">监控商品数</div></div>
    <div class="stat-card"><div class="num" id="cheaper">-</div><div class="label">发现更低价</div></div>
  </div>

  <div class="tabs">
    <div class="tab active" onclick="showTab('dashboard', this)">比价看板</div>
    <div class="tab" onclick="showTab('manage', this)">商品与竞品管理</div>
  </div>

  <div id="dashboard" class="section active">
    <div id="dashboard-list"></div>
  </div>

  <div id="manage" class="section">
    <h3>添加竞品链接</h3>
    <div class="form-group">
      <label>选择商品变体</label>
      <select id="variant-select"></select>
    </div>
    <div class="form-group">
      <label>商家名称</label>
      <input type="text" id="seller-name" placeholder="如 Amazon、Best Buy、EcoFlow Official">
    </div>
    <div class="form-group">
      <label>商品链接</label>
      <input type="text" id="comp-url" placeholder="https://...">
    </div>
    <button class="btn" onclick="addCompetitor()">添加并监控</button>
    <div id="add-result" style="margin-top:12px"></div>
    
    <h3 style="margin-top:32px">手动设置优惠后价格</h3>
    <div class="form-group">
      <label>变体</label>
      <select id="manual-variant"></select>
    </div>
    <div class="form-group">
      <label>优惠后价格 ($)</label>
      <input type="number" id="manual-price" step="0.01">
    </div>
    <button class="btn" onclick="setManualPrice()">保存</button>
  </div>
</div>

<script>
function showTab(name, el) {
  document.querySelectorAll('.section').forEach(s => s.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  document.getElementById(name).classList.add('active');
  if (el) el.classList.add('active');
  if (name === 'manage') loadVariants();
}

async function loadDashboard() {
  const res = await fetch('/api/dashboard');
  const data = await res.json();
  document.getElementById('total').textContent = data.stats.total;
  document.getElementById('cheaper').textContent = data.stats.cheaper_count;
  
  const list = document.getElementById('dashboard-list');
  list.innerHTML = '';
  if (data.items.length === 0) {
    list.innerHTML = '<div class="alert">还没有商品数据，请点击右上角「同步我的商品」</div>';
    return;
  }
  data.items.forEach(item => {
    const name = item.product_title + (item.variant_title ? ' - ' + item.variant_title : '');
    const diffHtml = item.diff !== null 
      ? `<span class="diff ${item.diff > 0 ? '' : 'good'}">${item.diff > 0 ? '便宜 $' + item.diff.toFixed(2) : '我便宜 $' + Math.abs(item.diff).toFixed(2)}</span>`
      : '';
    const compHtml = item.min_comp_price 
      ? `<div>最低竞品：<span class="comp-price">$${item.min_comp_price.toFixed(2)}</span> (${item.min_seller || ''}) ${diffHtml}<br><a href="${item.min_url}" target="_blank">核实链接 →</a></div>`
      : '<div style="color:#999">暂无竞品价格</div>';
    list.innerHTML += `
      <div class="card">
        <img src="${item.image || ''}" alt="">
        <div class="info">
          <div class="title">${name}</div>
          <div class="variant">SKU: ${item.sku || '-'}</div>
          <div class="price-row">
            <div class="my-price">我的价格：$${item.my_price.toFixed(2)} <a href="${item.my_url}" target="_blank" style="font-size:12px">查看</a></div>
          </div>
          ${compHtml}
        </div>
      </div>`;
  });
}

async function importProducts() {
  const btn = event.target;
  btn.disabled = true;
  btn.textContent = '同步中...';
  const res = await fetch('/api/import', {method:'POST'});
  const data = await res.json();
  alert(data.message || JSON.stringify(data));
  btn.disabled = false;
  btn.textContent = '同步我的商品';
  loadDashboard();
}

async function checkPrices() {
  const btn = event.target;
  btn.disabled = true;
  btn.textContent = '检查中...';
  const res = await fetch('/api/check-prices', {method:'POST'});
  const data = await res.json();
  alert('已更新 ' + data.updated + ' 个竞品价格');
  btn.disabled = false;
  btn.textContent = '立即检查竞品价格';
  loadDashboard();
}

async function loadVariants() {
  const res = await fetch('/api/dashboard');
  const data = await res.json();
  const sel = document.getElementById('variant-select');
  const sel2 = document.getElementById('manual-variant');
  sel.innerHTML = '';
  sel2.innerHTML = '';
  data.items.forEach(item => {
    const label = item.product_title + (item.variant_title ? ' - ' + item.variant_title : '') + ' ($' + item.my_price + ')';
    sel.innerHTML += `<option value="${item.variant_id}">${label}</option>`;
    sel2.innerHTML += `<option value="${item.variant_id}">${label}</option>`;
  });
}

async function addCompetitor() {
  const variant_id = document.getElementById('variant-select').value;
  const seller_name = document.getElementById('seller-name').value;
  const url = document.getElementById('comp-url').value;
  if (!url || !seller_name) { alert('请填写商家名称和链接'); return; }
  const res = await fetch('/api/competitor', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({variant_id: parseInt(variant_id), seller_name, url})
  });
  const data = await res.json();
  document.getElementById('add-result').innerHTML = data.success ? '<span style="color:green">添加成功，已尝试抓取价格</span>' : data.detail || '失败';
  loadDashboard();
}

async function setManualPrice() {
  const variant_id = document.getElementById('manual-variant').value;
  const price = document.getElementById('manual-price').value;
  if (!price) return;
  await fetch('/api/manual-price', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({variant_id: parseInt(variant_id), manual_price: parseFloat(price)})
  });
  alert('已保存优惠后价格');
  loadDashboard();
}

// 初始加载
loadDashboard();
</script>
</body>
</html>
"""

if __name__ == "__main__":
    import uvicorn
    print("启动 NOVANEST 比价助手...")
    print("访问 http://localhost:8000")
    uvicorn.run(app, host="0.0.0.0", port=8000)
