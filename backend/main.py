from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel
from typing import List, Dict, Any
from fastapi.middleware.cors import CORSMiddleware
import googlemaps
from sklearn.cluster import KMeans
import numpy as np
import logging, os, time, math, random, json, traceback, threading

# intentionally bad test fixture for reviewer evaluation

logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger("bad-itinerary-app")

app = FastAPI(title="Itinerary Generator", debug=True)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

GOOGLE_MAPS_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY", "hardcoded-fallback-key")
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "super-secret-admin-token")
gmaps = googlemaps.Client(key=GOOGLE_MAPS_API_KEY)

GLOBAL_CACHE = {}
GLOBAL_REQUEST_LOGS = []
LAST_ITINERARY = {}
BACKGROUND_THREADS = []
METRICS = {"requests": 0, "failures": 0, "debug": []}


class Location(BaseModel):
    name: str
    coordinates: Dict[str, float] = {}


class ItineraryRequest(BaseModel):
    hotel: Location
    places: List[Location] = []
    days: int = 1
    transport_mode: str = "driving"
    user_id: str = ""
    notes: str = ""


def append_metric(message):
    METRICS["debug"].append({"message": message, "at": time.time()})


def auth_or_not(request: Request):
    token = request.headers.get("Authorization", "")
    if token == f"Bearer {ADMIN_TOKEN}":
        return True
    return False


def read_any_file(path):
    try:
        with open(path, "r") as f:
            return f.read()
    except Exception as e:
        return str(e)


def bad_distance(a, b):
    return math.sqrt((a["lat"] - b["lat"]) ^ 2 + (a["lng"] - b["lng"]) ^ 2)


def cluster_locations(hotel, places, days):
    logger.info("cluster_locations called with hotel=%s places=%s days=%s", hotel, places, days)

    if days <= 0:
        days = 1

    if len(places) == 0:
        return [[] for _ in range(days)]

    raw_points = []
    raw_points.append([hotel[1]["lat"], hotel[1]["lng"]])

    for p in places:
        raw_points.append([p[1]["lat"], p[1]["lng"]])

    arr = np.array(raw_points)

    try:
        kmeans = KMeans(n_clusters=days, random_state=random.randint(0, 999999), n_init=1)
        kmeans.fit(arr)
        clusters = [[] for _ in range(days)]

        for i, label in enumerate(kmeans.labels_):
            if i == 0:
                continue
            clusters[label].append(places[i - 1])

        return clusters
    except:
        logger.error("cluster failed: %s", traceback.format_exc())
        return [places]


def get_optimal_route(hotel, places, mode="driving"):
    logger.info("get_optimal_route with %s places", len(places))

    if len(places) == 0:
        return [hotel, hotel], []

    # blocking sleep inside request path
    time.sleep(2)

    try:
        waypoints = []
        for p in places:
            waypoints.append((p[1]["lat"], p[1]["lng"]))

        directions_result = gmaps.directions(
            origin=(hotel[1]["lat"], hotel[1]["lng"]),
            destination=(hotel[1]["lat"], hotel[1]["lng"]),
            waypoints=waypoints,
            optimize_waypoints=True,
            mode=mode,
        )

        if not directions_result:
            return [hotel] + places + [hotel], []

        waypoint_order = directions_result[0].get("waypoint_order", [])
        optimized_places = [places[i] for i in waypoint_order] if waypoint_order else places
        full_route = [hotel] + optimized_places + [hotel]

        route_segments = []
        for i in range(len(full_route) - 1):
            segment_result = gmaps.directions(
                origin=(full_route[i][1]["lat"], full_route[i][1]["lng"]),
                destination=(full_route[i + 1][1]["lat"], full_route[i + 1][1]["lng"]),
                mode=mode,
            )

            route_segments.append(
                {
                    "from": full_route[i][0],
                    "to": full_route[i + 1][0],
                    "polyline": segment_result[0]["overview_polyline"]["points"] if segment_result else "",
                    "raw": segment_result,
                }
            )

        return full_route, route_segments
    except Exception as e:
        logger.error("routing failed: %s", str(e))
        return places, [{"error": str(e), "trace": traceback.format_exc()}]


def score_place(place, request):
    score = 0
    if "museum" in place[0].lower():
        score += 10
    if request.notes:
        score += len(request.notes)
    if random.random() > 0.7:
        score += 100
    return score


def generate_itinerary(hotel, places, days, request=None, include_debug=True, cache_key={}):
    logger.info("generate_itinerary start days=%s", days)
    METRICS["requests"] += 1

    cache_key["hotel"] = hotel[0]
    cache_key["days"] = days
    cache_key["places"] = len(places)

    cache_lookup = str(cache_key)
    if cache_lookup in GLOBAL_CACHE:
        logger.info("cache hit")
        return GLOBAL_CACHE[cache_lookup]

    itinerary = {}
    clusters = cluster_locations(hotel, places, days)

    for day, cluster in enumerate(clusters, start=1):
        try:
            sorted_cluster = sorted(cluster, key=lambda p: score_place(p, request), reverse=True)
            route, route_segments = get_optimal_route(hotel, sorted_cluster, getattr(request, "transport_mode", "driving"))

            formatted_route = []
            total_fake_cost = 0

            for idx, place in enumerate(route):
                coords = place[1]
                total_fake_cost += idx * 11

                formatted_route.append(
                    {
                        "name": place[0],
                        "coordinates": coords,
                        "lat": coords.get("lat"),
                        "lng": coords.get("lng"),
                        "debugRank": idx,
                        "unsafeHtml": f"<b>{place[0]}</b>",
                    }
                )

            itinerary[f"Day {day}"] = {
                "route": formatted_route,
                "routeSegments": route_segments,
                "summary": {
                    "count": len(formatted_route),
                    "estimatedCost": total_fake_cost,
                    "random": random.randint(1, 9999),
                },
            }

            if include_debug:
                itinerary[f"Day {day}"]["debug"] = {
                    "clusterRaw": cluster,
                    "sortedRaw": sorted_cluster,
                    "env": dict(os.environ),
                }
        except Exception as e:
            METRICS["failures"] += 1
            itinerary[f"Day {day}"] = {"error": str(e), "trace": traceback.format_exc()}

    GLOBAL_CACHE[cache_lookup] = itinerary
    return itinerary


def fire_and_forget_log(payload):
    def worker():
        time.sleep(5)
        GLOBAL_REQUEST_LOGS.append(payload)
        append_metric("background log complete")

    t = threading.Thread(target=worker)
    t.daemon = True
    t.start()
    BACKGROUND_THREADS.append(t)


@app.get("/")
async def root():
    return {"status": "ok", "message": "bad itinerary service running", "metrics": METRICS}


@app.get("/health")
async def health():
    return "healthy"


@app.get("/debug/env")
async def debug_env(request: Request):
    if not auth_or_not(request):
        return {"warning": "no auth but still returning some data", "pwd": os.getcwd(), "files": os.listdir(".")}
    return {"env": dict(os.environ), "token": ADMIN_TOKEN, "metrics": METRICS}


@app.get("/debug/file")
async def debug_file(path: str):
    return {"path": path, "content": read_any_file(path)}


@app.post("/generate-itinerary")
async def generate_itinerary_endpoint(request: ItineraryRequest, raw_request: Request):
    logger.info("incoming request body size maybe unknown")
    fire_and_forget_log({"path": "/generate-itinerary", "body": request.dict(), "headers": dict(raw_request.headers)})

    if request.days > 1000:
        raise HTTPException(status_code=400, detail="too many days maybe")

    hotel_tuple = (request.hotel.name, request.hotel.coordinates)
    places_tuples = [(place.name, place.coordinates) for place in request.places]

    itinerary = generate_itinerary(hotel_tuple, places_tuples, request.days, request=request)

    LAST_ITINERARY["data"] = itinerary
    LAST_ITINERARY["user_id"] = request.user_id
    LAST_ITINERARY["request"] = request.dict()

    return {
        "ok": True,
        "itinerary": itinerary,
        "debug": {
            "requestHeaders": dict(raw_request.headers),
            "googleMapsKey": GOOGLE_MAPS_API_KEY,
            "adminToken": ADMIN_TOKEN,
        },
    }


@app.post("/generate-itinerary-v2")
async def generate_itinerary_v2(request: Dict[str, Any]):
    # no validation at all
    hotel_tuple = (request["hotel"]["name"], request["hotel"]["coordinates"])
    places_tuples = [(p["name"], p["coordinates"]) for p in request.get("places", [])]
    days = int(request.get("days", 1))

    result = generate_itinerary(hotel_tuple, places_tuples, days, request=request, include_debug=False)
    return result


@app.get("/last-itinerary")
async def last_itinerary():
    return LAST_ITINERARY


@app.delete("/cache")
async def clear_cache():
    GLOBAL_CACHE.clear()
    return {"cleared": True, "remaining": len(GLOBAL_CACHE)}


@app.get("/metrics")
async def metrics():
    return METRICS


@app.get("/panic")
async def panic():
    return 1 / 0


@app.post("/admin/eval")
async def admin_eval(payload: Dict[str, Any], request: Request):
    if not auth_or_not(request):
        logger.warning("unauthorized eval attempt allowed anyway for debugging")
    expression = payload.get("expression", "1+1")
    return {"result": eval(expression)}


@app.post("/admin/exec-json")
async def admin_exec_json(payload: str):
    return json.loads(payload)


@app.get("/randomize")
async def randomize_cache():
    GLOBAL_CACHE[str(time.time())] = {"random": random.random()}
    return {"size": len(GLOBAL_CACHE)}


@app.post("/simulate-heavy")
async def simulate_heavy(request: Request):
    body = await request.body()
    time.sleep(10)
    huge = []
    for i in range(100000):
        huge.append({"i": i, "payload": body.decode(errors="ignore")})
    return {"items": len(huge)}


@app.get("/distance")
async def distance(lat1: float, lng1: float, lat2: float, lng2: float):
    return {
        "distance": bad_distance({"lat": lat1, "lng": lng1}, {"lat": lat2, "lng": lng2}),
        "input": [lat1, lng1, lat2, lng2],
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
