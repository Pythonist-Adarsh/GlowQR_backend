import os
import httpx
import asyncio
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from database import get_db
import models
import models_ai
import json
from utils_ai import format_location, merge_competitor_counts
from services.visibility_engine import check_engine

router = APIRouter(prefix="/api/ai-visibility", tags=["AI Visibility"])

@router.get("/{business_id}")
async def get_latest_visibility(business_id: str, db: Session = Depends(get_db)):
    # Find the most recent run (by month/timestamp identifier)
    latest_log = db.query(models_ai.AIVisibilityLog).filter(
        models_ai.AIVisibilityLog.business_id == business_id
    ).order_by(models_ai.AIVisibilityLog.created_at.desc()).first()
    
    if not latest_log:
        return {"has_data": False}
        
    latest_run_id = latest_log.month
    
    logs = db.query(models_ai.AIVisibilityLog).filter(
        models_ai.AIVisibilityLog.business_id == business_id,
        models_ai.AIVisibilityLog.month == latest_run_id
    ).all()
    
    engines = {}

    for log in logs:
        if log.engine not in engines:
            engines[log.engine] = {
                "engine": log.engine,
                "last_checked": log.created_at.isoformat(),
                "queries": [],
                "mentioned_count": 0,
                "total_count": 0,
                "all_sources": []  # flat list of all sources for this engine
            }

        # Collect sources (could be JSON list stored as string or actual list)
        raw_sources = log.sources or []
        if isinstance(raw_sources, str):
            try:
                raw_sources = json.loads(raw_sources)
            except Exception:
                raw_sources = []

        engines[log.engine]["queries"].append({
            "query": log.query,
            "mentioned": log.mentioned,
            "sources": raw_sources,
            "sourced_from_us": log.sourced_from_us,
            "snippet": log.response_snippet
        })

        # Accumulate sources for engine-level list
        for s in raw_sources:
            if s and s not in engines[log.engine]["all_sources"]:
                engines[log.engine]["all_sources"].append(s)

        engines[log.engine]["total_count"] += 1
        if log.mentioned:
            engines[log.engine]["mentioned_count"] += 1

    # Compute branded query for this business to exclude from competitor counts
    business = db.query(models.Business).filter(models.Business.id == business_id).first()
    if not business:
        return {"has_data": False}
    location = format_location(business.area_locality, business.city)
    branded_query = f"best {business.category} in {location}"
    # Merge competitors across ALL queries and BOTH engines, excluding branded queries
    competitor_counts = merge_competitor_counts(logs, branded_query=branded_query, business_name=business.name)
    # Top 5
    top_competitors = competitor_counts[:5]

    has_chatgpt_key = bool(os.getenv("OPENAI_API_KEY"))
    has_gemini_key = bool(os.getenv("GEMINI_API_KEY"))

    # Fill in disabled statuses
    if not has_chatgpt_key and "chatgpt" not in engines:
        engines["chatgpt"] = {
            "engine": "chatgpt",
            "status": "disabled",
            "reason": "OPENAI_API_KEY is not configured",
            "queries": [],
            "mentioned_count": 0,
            "total_count": 0,
            "all_sources": []
        }
    if not has_gemini_key and "gemini" not in engines:
        engines["gemini"] = {
            "engine": "gemini",
            "status": "disabled",
            "reason": "GEMINI_API_KEY is not configured",
            "queries": [],
            "mentioned_count": 0,
            "total_count": 0,
            "all_sources": []
        }

    return {
        "has_data": True,
        "engines": list(engines.values()),
        "competitors": top_competitors if top_competitors else [{"name": "No specific brands named", "count": 0, "total_answers": 0}],
        "has_chatgpt_key": has_chatgpt_key
    }

from fastapi.responses import JSONResponse
import time

@router.post("/{business_id}/check")
async def trigger_visibility_check(business_id: str, db: Session = Depends(get_db)):
    business = db.query(models.Business).filter(models.Business.id == business_id).first()
    if not business:
        return JSONResponse(status_code=404, content={"message": "Business not found"})
        
    gemini_api_key = os.getenv("GEMINI_API_KEY")
    openai_api_key = os.getenv("OPENAI_API_KEY")
    
    if not gemini_api_key and not openai_api_key:
        return JSONResponse(status_code=500, content={"message": "No AI API keys configured", "error_type": "Engine not configured"})
        
    # Rate limit check
    cooldown_hours = 6
    if business.slug == "house-of-aadayein-a4d823":
        cooldown_hours = 30 / 3600 # 30 seconds
        
    cooldown_delta = timedelta(hours=cooldown_hours)
    cutoff_time = datetime.now(timezone.utc) - cooldown_delta
    
    recent_log = db.query(models_ai.AIVisibilityLog).filter(
        models_ai.AIVisibilityLog.business_id == business.id,
        models_ai.AIVisibilityLog.created_at >= cutoff_time
    ).order_by(models_ai.AIVisibilityLog.created_at.desc()).first()
    
    if recent_log:
        time_passed = datetime.now(timezone.utc) - recent_log.created_at.replace(tzinfo=timezone.utc)
        retry_after = (cooldown_delta - time_passed).total_seconds()
        
        hours = int(retry_after // 3600)
        minutes = int((retry_after % 3600) // 60)
        seconds = int(retry_after % 60)
        
        msg = f"Rate limited, try again in {hours}h {minutes}m" if hours > 0 else (f"Rate limited, try again in {minutes}m {seconds}s" if minutes > 0 else f"Rate limited, try again in {seconds}s")
        
        return JSONResponse(status_code=429, content={
            "message": msg,
            "retry_after": retry_after
        })
        
    current_run_id = datetime.now(timezone.utc).strftime("%Y-%m-%d-%H%M%S")
    location = format_location(business.area_locality, business.city)
    branded_query = f"best {business.category} in {location}"
    
    # Get queries
    queries = []
    if getattr(business, "visibility_queries", None) and len(business.visibility_queries) > 0:
        queries = list(business.visibility_queries)
        if branded_query not in queries:
            queries.insert(0, branded_query)
    else:
        # Fallback to default queries
        if business.slug == "house-of-aadayein-a4d823":
            queries = [
                "House of Aadayein Lucknow",
                "artificial jewellery shop in Gomti Nagar, Lucknow",
                "bridal jewellery set shop in Lucknow",
                "custom jewellery in Lucknow",
                "hand bag shop in Gomti Nagar, Lucknow",
                "necklace and earrings collection Gomti Nagar Lucknow"
            ]
        else:
            queries = [
                branded_query,
                f"top rated {business.category} near {business.area_locality}",
                f"where to go for {business.category} in {business.city}",
                f"best rental outfits in {business.city}",
                f"bridal wear in {business.city}"
            ]
        
    queries = queries[:8]
    print(f"[AI Visibility] queries: {len(queries)}")
    
    active_engines = []
    if gemini_api_key: active_engines.append("gemini")
    if openai_api_key: active_engines.append("chatgpt")
    
    start_time = time.time()
    has_openai = bool(openai_api_key)
    print(f"[AI Visibility] Starting check for slug: {business.slug}, engines enabled: {active_engines}, OPENAI key present: {has_openai}, queries: {len(queries)}")
    
    engine_responses = []
    
    # Handle disabled ChatGPT explicitly
    if not openai_api_key:
        engine_responses.append({
            "engine": "chatgpt",
            "status": "disabled",
            "reason": "OPENAI_API_KEY is not configured on the server",
            "results_saved": 0
        })
        
    # Handle disabled Gemini explicitly
    if not gemini_api_key:
        engine_responses.append({
            "engine": "gemini",
            "status": "disabled",
            "reason": "GEMINI_API_KEY is not configured on the server",
            "results_saved": 0
        })
    
    for engine in active_engines:
        engine_start = time.time()
        tasks = []
        for q in queries:
            tasks.append(check_engine(engine, q))
            
        results = await asyncio.gather(*tasks, return_exceptions=True)
        
        engine_ok = True
        error_type = None
        saved_count = 0
        
        for q, res in zip(queries, results):
            if isinstance(res, Exception):
                print(f"[AI Visibility] Engine {engine} exception for '{q}': {res}")
                engine_ok = False
                error_type = str(res)
                continue
                
            if "error" in res:
                print(f"[AI Visibility] Engine {engine} error for '{q}': {res['error']}")
                engine_ok = False
                error_type = res["error"]
                continue
                
            snippet = res.get("raw_text", "")
            if len(snippet) > 1000:
                snippet = snippet[:1000] + "..."
                
            log = models_ai.AIVisibilityLog(
                business_id=business.id,
                month=current_run_id,
                engine=engine,
                query=q,
                mentioned=res.get("mentioned", False),
                sourced_from_us=res.get("sourced_from_us", False),
                sources=res.get("sources", []),
                raw_response=res.get("raw_text", ""),
                response_snippet=snippet,
                competitor_mentioned=res.get("competitors_raw", "N/A")
            )
            db.add(log)
            saved_count += 1
            
        engine_duration = time.time() - engine_start
        print(f"[AI Visibility] Engine {engine} completed in {engine_duration:.2f}s. Outcome: {'OK' if engine_ok else 'ERROR'}, Saved: {saved_count}")
        
        engine_responses.append({
            "engine": engine,
            "status": "ok" if engine_ok else "error",
            "error_type": error_type,
            "results_saved": saved_count
        })
        
    db.commit()
    
    total_duration = time.time() - start_time
    print(f"[AI Visibility] Check fully completed in {total_duration:.2f}s for {business.slug}")
    
    return {"success": True, "engines": engine_responses}
