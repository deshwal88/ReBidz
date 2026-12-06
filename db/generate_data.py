#!/usr/bin/env python3
"""
Thrift Store Auction: data generator.

Rebuilds the whole database from empty: creates the tables (schema.sql), simulates three years of
store activity, bulk-loads every table with COPY, adds foreign keys and indexes (indexes.sql),
runs ANALYZE, and prints a size and timing report for the project page.

Usage
    pip install "psycopg[binary]" numpy faker
    export DATABASE_URL="postgresql://user:pass@host:5432/dbname"
    python generate_data.py                  # full size: ~1.1M bids
    python generate_data.py --scale 0.02     # tiny test build in a few seconds

Options
    --dsn URL            database connection (default: $DATABASE_URL)
    --scale X            size multiplier for users and listings (default 1.0)
    --seed N             random seed; the same seed rebuilds the same data (default 42)
    --years N            years of history ending now (default 3)
    --demo-password PW   password for the three demo sign-ins (default: Thrift-Demo-2026)
    --report FILE        also write the report as Markdown (default: load_report.md)
    --showcase FILE      CSV of real, photographed items (see showcase.csv): they become the ONLY live auctions;
                         every generated auction closes at least 10 days before the end of the history
    --end-date "Y-M-D H:M"  end the history at a fixed local time instead of now, so rebuilds are identical

On Neon, load through the DIRECT connection string, not the pooled one.

What the data looks like (and why):
  * Listings grow from ~50 to ~100 a day (Mon–Sat); each runs as a 7-day auction closing in the evening,
    more often on weekends.
  * Each auction is simulated bid by bid: interested bidders get a private maximum near the item's market
    value, every bid beats the high by at least the minimum increment, bidders drop out at their maximum.
  * Skew: a few users place most bids (Pareto activity weights); most auctions get a handful of bids and a
    few draw crowds; a few categories regularly sell far above their opening price.
  * Timing: busy evenings, quiet nights, ~40% of bids in the final hour; a bid in the last 2 minutes adds
    2 minutes (soft close).
  * After the close: pickups within 3 days, ~7% no-shows (deposit forfeited, strike; the runner-up then wins
    automatically at their last bid). Unsold items, or items whose runner-up also missed pickup, are relisted
    once at a lower price; the rest stay on the shelf as item_status 'relist'.
  * Money: each user's wallet is replayed in time order, so balances equal the sum of the ledger, never go
    negative, and held_cents equals the holds that are live now.
Times are generated in America/New_York local time.
"""
import argparse, csv, hashlib, heapq, io, math, os, pathlib, secrets, sys, time
from array import array
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import psycopg
from faker import Faker

HERE = pathlib.Path(__file__).parent
NY = ZoneInfo("America/New_York")
DAY, HOUR, MIN = 86400.0, 3600.0, 60.0

# --------------------------------------------------------------------------- categories
# name, share of listings, median cost ($), cost spread, popularity, typical final/opening ratio
CATEGORIES = [
    ("Clothing - Tops", 8, 4, .5, 1.0, 1.6), ("Clothing - Bottoms", 6, 5, .5, .9, 1.5),
    ("Dresses", 4, 6, .6, .9, 1.6), ("Outerwear", 4, 12, .6, 1.2, 2.0),
    ("Vintage Outerwear", 1.5, 15, .6, 1.8, 3.6), ("Shoes", 5, 8, .6, 1.1, 1.8),
    ("Sneakers", 2, 15, .7, 1.6, 2.6), ("Bags & Purses", 3, 10, .7, 1.2, 1.9),
    ("Designer Bags", .8, 40, .8, 2.0, 4.0), ("Jewelry", 2.5, 6, .8, 1.0, 2.0),
    ("Watches", 1, 15, .9, 1.3, 2.4), ("Accessories", 3, 3, .5, .7, 1.4),
    ("Kids' Clothing", 4, 3, .5, .7, 1.3), ("Toys & Games", 4, 5, .6, .9, 1.6),
    ("Video Games", 2, 10, .6, 1.5, 2.2), ("Electronics", 3, 20, .8, 1.4, 1.9),
    ("Audio", 1.5, 18, .8, 1.3, 2.1), ("Cameras", .8, 25, .9, 1.4, 2.4),
    ("Books", 6, 2, .5, .6, 1.3), ("Textbooks", 2, 10, .6, 1.2, 1.7),
    ("Vinyl Records", 1.5, 6, .7, 1.7, 3.2), ("CDs & DVDs", 2, 1.5, .4, .4, 1.2),
    ("Kitchen", 5, 6, .6, .9, 1.6), ("Vintage Pyrex & Glassware", 1, 10, .6, 1.6, 2.9),
    ("Home Decor", 5, 6, .7, .8, 1.5), ("Furniture", 3, 30, .8, 1.3, 1.8),
    ("Mid-century Furniture", .6, 60, .7, 1.9, 3.0), ("Lamps & Lighting", 2, 10, .6, .9, 1.6),
    ("Art & Frames", 2, 8, .9, .8, 1.7), ("Collectibles", 2, 8, .9, 1.4, 2.5),
    ("Sports & Outdoors", 3, 10, .7, 1.0, 1.7), ("Bikes", .8, 40, .6, 1.4, 1.9),
    ("Tools & Hardware", 2, 10, .7, 1.0, 1.7), ("Musical Instruments", .8, 40, .8, 1.5, 2.2),
    ("Linens & Bedding", 2.5, 5, .5, .5, 1.3), ("Seasonal & Holiday", 1.5, 4, .6, .6, 1.4),
    ("Office & School Supplies", 1.5, 3, .5, .5, 1.3), ("Baby Gear", 1.5, 12, .6, 1.0, 1.6),
    ("Craft Supplies", 1.5, 3, .6, .6, 1.4), ("Small Appliances", 2, 12, .6, .9, 1.6),
]

# item types and brands per category, for titles
CATALOG = {
    "Clothing - Tops": (["Flannel Shirt", "Graphic Tee", "Oxford Button-Down", "Knit Sweater", "Polo Shirt", "Hoodie"],
                        ["Gap", "J.Crew", "Uniqlo", "Ralph Lauren", "Champion", "H&M", "Banana Republic"]),
    "Clothing - Bottoms": (["Straight-Leg Jeans", "Chinos", "Corduroy Pants", "Cargo Shorts", "Pleated Skirt"],
                           ["Levi's", "Wrangler", "Dockers", "Gap", "Lee", "Madewell"]),
    "Dresses": (["Wrap Dress", "Floral Midi Dress", "Slip Dress", "Sweater Dress", "Maxi Dress"],
                ["Anthropologie", "Free People", "Zara", "Ann Taylor", "Loft"]),
    "Outerwear": (["Puffer Jacket", "Rain Shell", "Wool Peacoat", "Fleece Jacket", "Parka"],
                  ["The North Face", "Columbia", "Patagonia", "L.L.Bean", "Eddie Bauer"]),
    "Vintage Outerwear": (["Trucker Jacket", "Leather Bomber", "Varsity Jacket", "Suede Fringe Jacket", "Chore Coat"],
                          ["Levi's", "Schott", "Carhartt", "Pendleton", "Woolrich", "Members Only"]),
    "Shoes": (["Leather Boots", "Loafers", "Ballet Flats", "Ankle Boots", "Oxfords"],
              ["Clarks", "Dr. Martens", "Steve Madden", "Cole Haan", "Timberland"]),
    "Sneakers": (["Running Shoes", "High-Top Sneakers", "Court Sneakers", "Skate Shoes"],
                 ["Nike", "Adidas", "New Balance", "Converse", "Vans", "Asics"]),
    "Bags & Purses": (["Leather Tote", "Crossbody Bag", "Backpack", "Clutch", "Duffel Bag"],
                      ["Fossil", "Kate Spade", "Herschel", "Vera Bradley", "Michael Kors"]),
    "Designer Bags": (["Leather Shoulder Bag", "Monogram Tote", "Quilted Crossbody", "Satchel"],
                      ["Coach", "Louis Vuitton", "Gucci", "Prada", "Longchamp", "Tory Burch"]),
    "Jewelry": (["Sterling Silver Necklace", "Beaded Bracelet", "Statement Earrings", "Brooch", "Cocktail Ring"],
                [None, "Monet", "Trifari", "Pandora", "Napier"]),
    "Watches": (["Quartz Wristwatch", "Automatic Watch", "Digital Watch", "Pocket Watch"],
                ["Timex", "Seiko", "Casio", "Citizen", "Bulova", "Fossil"]),
    "Accessories": (["Silk Scarf", "Leather Belt", "Wool Beanie", "Sunglasses", "Leather Gloves"],
                    [None, "Ray-Ban", "Coach", "Fossil", "Target"]),
    "Kids' Clothing": (["Kids' Jacket", "Toddler Outfit Set", "Kids' Sneakers", "School Uniform Shirt"],
                       ["Carter's", "OshKosh", "Gap Kids", "Old Navy"]),
    "Toys & Games": (["Board Game", "LEGO Set", "Jigsaw Puzzle", "Action Figure", "Plush Toy"],
                     ["Hasbro", "LEGO", "Mattel", "Ravensburger", "Fisher-Price"]),
    "Video Games": (["Game Console", "Video Game Cartridge", "Controller", "Handheld Console"],
                    ["Nintendo", "Sony PlayStation", "Xbox", "Sega"]),
    "Electronics": (["Tablet", "Laptop", "E-Reader", "Monitor", "Smartphone"],
                    ["Apple", "Samsung", "Dell", "Lenovo", "Amazon Kindle", "HP"]),
    "Audio": (["Bluetooth Speaker", "Over-Ear Headphones", "Turntable", "Stereo Receiver", "Cassette Deck"],
              ["Bose", "Sony", "JBL", "Audio-Technica", "Pioneer", "Technics"]),
    "Cameras": (["35mm Film Camera", "Digital Camera", "Instant Camera", "Camera Lens"],
                ["Canon", "Nikon", "Polaroid", "Pentax", "Fujifilm", "Minolta"]),
    "Books": (["Hardcover Novel", "Paperback Mystery", "Cookbook", "Biography", "Poetry Collection"],
              ["Penguin", "Vintage", "Random House", "HarperCollins", None]),
    "Textbooks": (["Calculus Textbook", "Intro Statistics Textbook", "Organic Chemistry Textbook",
                   "Microeconomics Textbook", "Physics Textbook"], ["Pearson", "Cengage", "McGraw Hill", "Wiley"]),
    "Vinyl Records": (["LP Record", "Classic Rock LP", "Jazz LP", "Soul 45", "Soundtrack LP"],
                      ["Columbia", "Motown", "Blue Note", "Atlantic", "Capitol"]),
    "CDs & DVDs": (["Music CD", "DVD Box Set", "Blu-ray Movie", "Audiobook CD"], [None]),
    "Kitchen": (["Cast Iron Skillet", "Stand Mixer Bowl", "Knife Set", "Dutch Oven", "Coffee Maker"],
                ["Lodge", "KitchenAid", "Cuisinart", "Le Creuset", "OXO"]),
    "Vintage Pyrex & Glassware": (["Pyrex Mixing Bowl Set", "Butterprint Casserole", "Depression Glass Set",
                                   "Corningware Dish", "Crystal Decanter"], ["Pyrex", "Corning", "Fire-King", "Anchor Hocking"]),
    "Home Decor": (["Ceramic Vase", "Wall Mirror", "Throw Pillow Set", "Candle Holders", "Woven Basket"],
                   ["West Elm", "Pottery Barn", "IKEA", "Target", None]),
    "Furniture": (["Bookshelf", "Desk", "Armchair", "Dining Chair Set", "Coffee Table", "Dresser"],
                  ["IKEA", "Ashley", "Crate & Barrel", "Wayfair", None]),
    "Mid-century Furniture": (["Teak Side Table", "Walnut Credenza", "Lounge Chair", "Sideboard"],
                              ["Lane", "Broyhill", "Drexel", "Heywood-Wakefield", None]),
    "Lamps & Lighting": (["Table Lamp", "Floor Lamp", "Desk Lamp", "Pendant Light"], ["IKEA", "Target", "West Elm", None]),
    "Art & Frames": (["Framed Print", "Oil Painting", "Watercolor", "Poster", "Picture Frame Set"], [None]),
    "Collectibles": (["Trading Card Lot", "Vintage Postcard Set", "Figurine", "Coin Set", "Comic Book"],
                     ["Pokemon", "Marvel", "Hummel", "Topps", "Funko", None]),
    "Sports & Outdoors": (["Camping Tent", "Yoga Mat", "Tennis Racket", "Golf Club Set", "Hiking Backpack"],
                          ["Coleman", "Wilson", "Callaway", "REI", "Osprey"]),
    "Bikes": (["Road Bike", "Mountain Bike", "Cruiser Bike", "Kids' Bike"], ["Trek", "Schwinn", "Specialized", "Giant"]),
    "Tools & Hardware": (["Cordless Drill", "Socket Set", "Circular Saw", "Tool Box", "Hand Plane"],
                         ["DeWalt", "Craftsman", "Black+Decker", "Makita", "Stanley"]),
    "Musical Instruments": (["Acoustic Guitar", "Electric Guitar", "Keyboard", "Ukulele", "Violin"],
                            ["Yamaha", "Fender", "Gibson", "Casio", "Epiphone"]),
    "Linens & Bedding": (["Quilt", "Duvet Cover", "Wool Blanket", "Tablecloth"], ["Pendleton", "Pottery Barn", "Target", None]),
    "Seasonal & Holiday": (["Holiday Ornament Set", "Halloween Decor", "Wreath", "String Lights"], [None]),
    "Office & School Supplies": (["Desk Organizer", "Graphing Calculator", "Backpack", "Fountain Pen"],
                                 ["Texas Instruments", "JanSport", "Parker", None]),
    "Baby Gear": (["Stroller", "High Chair", "Baby Carrier", "Crib Mobile"], ["Graco", "Chicco", "Ergobaby", "Fisher-Price"]),
    "Craft Supplies": (["Yarn Bundle", "Sewing Machine", "Fabric Lot", "Scrapbook Kit"], ["Singer", "Brother", None]),
    "Small Appliances": (["Toaster Oven", "Blender", "Slow Cooker", "Air Fryer", "Electric Kettle"],
                         ["Hamilton Beach", "Ninja", "Instant Pot", "Breville", "Crock-Pot"]),
}
DETAILS = ["Gently used", "Barely worn", "Some signs of wear", "Like new", "Vintage piece", "Tested and working",
           "Minor scuffs", "Clean and ready to use", "Original tags attached", "Small mark, priced accordingly"]
COLORS = ["Black", "Navy", "Brown", "Olive", "Cream", "Red", "Gray", "Blue", "Green", "Tan"]
CONDITIONS, CONDITION_P = ["new", "like_new", "good", "fair"], [.06, .24, .52, .18]
EVENING_H = np.array([0] * 17 + [.04, .10, .18, .26, .24, .13, .05], dtype=float); EVENING_H /= EVENING_H.sum()
BID_H = np.array([1, .6, .4, .3, .3, .4, .8, 1.5, 2, 2.5, 3, 3.5, 4, 3.8, 3.2, 3, 3.2, 4, 5, 6, 6.5, 6, 4.5, 2.5])
BID_H /= BID_H.sum()

def increment(cents):
    """Minimum raise over the current high bid."""
    return 25 if cents < 500 else 50 if cents < 2500 else 100 if cents < 10000 else 250 if cents < 25000 else 500

def werkzeug_hash(password):
    """Same format as werkzeug.security.generate_password_hash, so Flask can check it."""
    salt, it = secrets.token_hex(8), 600000
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), it).hex()
    return f"pbkdf2:sha256:{it}${salt}${dk}"

# --------------------------------------------------------------------------- generator
class Generator:
    def __init__(self, args):
        self.a = args
        self.rng = np.random.default_rng(args.seed)
        self.fake = Faker("en_US"); Faker.seed(args.seed)
        if args.end_date:
            now_local = datetime.strptime(args.end_date, "%Y-%m-%d %H:%M")
        else:
            now_local = datetime.now(NY).replace(tzinfo=None, microsecond=0)
        self.T0 = (now_local - timedelta(days=round(365 * args.years))).replace(hour=0, minute=0, second=0)
        self.NOW = (now_local - self.T0).total_seconds()          # all times: seconds since T0, local
        self.days = int(self.NOW // DAY)
        # with a showcase, every generated auction has closed before "now": the showcase items are the only live ones
        self.reg_limit = self.NOW - 11.5 * DAY if args.showcase else self.NOW - HOUR

    def ts(self, sec):
        """Seconds since T0 -> timestamptz literal."""
        if sec is None: return None
        return (self.T0 + timedelta(seconds=float(sec))).replace(tzinfo=NY).isoformat(sep=" ", timespec="milliseconds")

    def dow(self, sec):
        return (self.T0 + timedelta(seconds=float(sec))).weekday()   # Mon=0

    # ---------------------------------------------------------------- people
    def make_users(self):
        r, n = self.rng, max(200, int(40000 * self.a.scale))
        # sign-ups: a founding group, then growth over the years (more recent = more sign-ups)
        signup = np.where(r.random(n) < .12, r.uniform(0, 30 * DAY, n), self.NOW * np.sqrt(r.random(n)))
        signup = np.sort(signup)
        self.u_signup = signup
        self.u_weight = (1 - r.random(n)) ** (-1 / 1.15)                     # Pareto activity: a few heavy bidders
        self.u_weight = np.minimum(self.u_weight, np.quantile(self.u_weight, .999))
        self.u_cum = np.cumsum(self.u_weight)
        self.u_noshow = r.choice([.05, .18, .45], size=n, p=[.70, .21, .09])  # chance of not picking up a win
        names = [self.fake.name() for _ in range(n)]
        self.users = []                                                      # rows, in user_id order
        for i, nm in enumerate(names):
            first, last = nm.split(" ")[0].lower(), nm.split(" ")[-1].lower()
            email = f"{''.join(c for c in first if c.isalpha())}.{''.join(c for c in last if c.isalpha())}{i + 1}@example.com"
            self.users.append(["bidder", nm, email, "!", signup[i]])
        # demo bidder: an early, active, reliable user with a real history
        early = np.arange(min(n, max(50, n // 20)))
        cand = early[self.u_noshow[early] == .05]
        target = np.quantile(self.u_weight, .97)                             # active, but not the busiest bidder
        d = int(cand[np.argmin(np.abs(self.u_weight[cand] - target))])
        self.demo_bidder = d
        self.users[d][1], self.users[d][2] = "Demo Bidder", "bidder@demo.edu"
        self.users[d][3] = werkzeug_hash(self.a.demo_password)
        self.n_bidders = n
        # staff and owners (do not bid)
        self.staff = []
        for k in range(8):
            self.users.append(["staff", self.fake.name(), f"staff{k + 1}@secondroundthrift.example", "!", r.uniform(0, 20 * DAY)])
            self.staff.append(len(self.users) - 1)
        self.users[self.staff[0]][1:4] = ["Demo Staff", "staff@demo.edu", werkzeug_hash(self.a.demo_password)]
        self.users.append(["owner", "Demo Owner", "owner@demo.edu", werkzeug_hash(self.a.demo_password), 0.0])
        self.users.append(["owner", self.fake.name(), "owner2@secondroundthrift.example", "!", 0.0])
        self.win_count = np.zeros(len(self.users), dtype=np.int32)
        self.no_shows = np.zeros(len(self.users), dtype=np.int16)
        self.suspended_at = {}                                               # user index -> time
        self.last_bid = np.full(len(self.users), -1.0)

    def pick_users(self, k, before, exclude=None):
        """k activity-weighted bidders who had signed up before time `before`."""
        m = int(np.searchsorted(self.u_signup, before))
        if m == 0: return np.empty(0, dtype=np.int64)
        idx = np.searchsorted(self.u_cum, self.rng.random(k) * self.u_cum[m - 1])
        idx = np.unique(np.minimum(idx, m - 1))
        if exclude:
            idx = np.array([i for i in idx if i not in exclude], dtype=np.int64)
        return idx

    # ---------------------------------------------------------------- catalogue
    def make_items(self):
        r = self.rng
        cats = CATEGORIES
        share = np.array([c[1] for c in cats], dtype=float); share /= share.sum()
        self.items, self.details, self.listings = [], [], []
        for day in range(self.days + 1):
            t_day = day * DAY
            if self.dow(t_day) == 6: continue                               # closed Sundays
            rate = (60 + 60 * day / max(1, self.days)) * 7 / 6 * self.a.scale
            for _ in range(r.poisson(rate)):
                c = int(r.choice(len(cats), p=share))
                name, _, med, spread, pop, uplift = cats[c]
                types, brands = CATALOG[name]
                typ, brand = types[r.integers(len(types))], brands[r.integers(len(brands))]
                color = COLORS[r.integers(len(COLORS))] if r.random() < .35 else None
                title = " ".join(x for x in [brand, color, typ] if x)
                cond = CONDITIONS[int(r.choice(4, p=CONDITION_P))]
                donated = r.random() < .2
                cost = 0 if donated else max(25, int(round(med * 100 * r.lognormal(0, spread) / 25) * 25))
                created = t_day + r.uniform(9.5 * HOUR, 18.5 * HOUR)
                if created >= self.reg_limit - 2 * HOUR: continue
                staff = self.staff[r.integers(len(self.staff))]
                self.items.append([c + 1, staff, title, brand, cond, cost, None, "generated", created])
                self.details.append(f"{DETAILS[r.integers(len(DETAILS))]}. {title}, {cond.replace('_', ' ')} condition. "
                                    f"Pickup in store in New Brunswick within 3 days of winning.")
                # opening price: owner's rule (cost + 10%); donated items open at about half the category's typical cost
                base = cost * 1.10 if cost else med * 100 * .5 * r.lognormal(0, .3)
                opening = max(100, int(round(base / 50) * 50))
                value = opening * r.lognormal(math.log(1 + (uplift - 1) * .75) + .1, .4)            # what the market will pay
                self.listings.append((len(self.items) - 1, created, opening, value, pop))

    # ---------------------------------------------------------------- auctions
    def schedule(self, start):
        """End time: 7 days later, in the evening, more often on a weekend."""
        r = self.rng
        end_day = math.floor((start + 7 * DAY) / DAY)
        if r.random() < .4:
            while self.dow(end_day * DAY) not in (4, 5, 6): end_day += 1
        return end_day * DAY + (r.choice(24, p=EVENING_H) + r.random()) * HOUR

    def simulate(self, a):
        """Plays one auction out bid by bid. Fills a['bids'] = [(user, amount, time)], end, extensions."""
        r = self.rng
        start, end0, opening, value, pop = a["start"], a["end0"], a["opening"], a["value"], a["pop"]
        mu = 17.0 * pop * (value / opening) ** .3
        n = r.negative_binomial(.5, .5 / (.5 + mu))                          # interested bidders, heavy-tailed
        bids = []
        if n:
            users = self.pick_users(n, start, exclude=self.banned_after(start))
            if a.get("force"): users = np.unique(np.append(users, a["force"])).astype(np.int64)
            if len(users):
                maxes = value * r.lognormal(0, .3, len(users))
                sniper = r.random(len(users)) < .1                           # bids their maximum in one go
                leader, nxt = -1, opening
                for _ in range(400):
                    cand = [i for i in range(len(users)) if i != leader and maxes[i] >= nxt]
                    if not cand: break
                    i = cand[r.integers(len(cand))]
                    if sniper[i]:
                        amt = int(maxes[i])
                    else:
                        jump = 0 if r.random() < .8 else r.integers(1, 4)
                        amt = int(min(maxes[i], nxt + jump * increment(nxt)))
                    amt = max(amt, nxt)
                    bids.append([int(users[i]), amt])
                    leader, nxt = i, amt + increment(amt)
        # times: early bids follow the daily rhythm; ~40% land in the final hour, bunched near the end
        b = len(bids)
        if b:
            late = r.random(b) < .4
            times = np.empty(b)
            nl = int(late.sum())
            times[late] = end0 - HOUR * r.random(nl) ** 1.6
            ne = b - nl
            span_days = max(1, int((end0 - HOUR - start) // DAY))
            day0 = math.floor(start / DAY)
            d = day0 + r.integers(0, span_days + 1, ne)
            t = d * DAY + (r.choice(24, size=ne, p=BID_H) + r.random(ne)) * HOUR
            times[~late] = np.clip(t, start + MIN, end0 - HOUR)
            times.sort()
            # soft close: a bid in the last 2 minutes adds 2 minutes; the war continues into the extension
            end, ext = end0, 0
            for k in range(b):
                if k and times[k] <= times[k - 1]: times[k] = times[k - 1] + r.uniform(1, 15)
                if k and times[k - 1] > end0 - 120 and times[k] > end0 - 120:
                    times[k] = times[k - 1] + r.uniform(20, 115)       # the war carries on into the extension
                if times[k] > end - 120:
                    end += 120; ext += 1
            # auctions still running: keep only bids already placed
            if end > self.NOW:
                keep = times <= self.NOW
                bids = [bd for bd, kp in zip(bids, keep) if kp]
                times = times[keep]
                ext = int(sum(1 for t_ in times if t_ > end0 - 120))
                end = end0 + 120 * ext
            for bd, t_ in zip(bids, times):
                bd.append(float(t_))
                if t_ > self.last_bid[bd[0]]: self.last_bid[bd[0]] = t_
            a["end"], a["ext"] = end, ext
        else:
            a["end"], a["ext"] = end0, 0
        a["bids"] = bids

    def banned_after(self, t):
        return {u for u, ts in self.suspended_at.items() if ts <= t} or None

    def new_auction(self, item, start, opening, value, pop, relist_of=None):
        a = dict(item=item, start=start, end0=self.schedule(start), opening=opening, value=value, pop=pop,
                 relist_of=relist_of, status=None, idx=len(self.auctions))
        self.auctions.append(a)
        self.simulate(a)
        return a

    def make_auctions(self):
        r = self.rng
        self.auctions = []
        for item, created, opening, value, pop in self.listings:
            a = self.new_auction(item, created + r.uniform(5 * MIN, 2 * HOUR), opening, value, pop)
            if not a["bids"] and a["end"] < self.NOW:
                a["status"] = "unsold"
                self.maybe_relist(a, .6)
        self.add_showcase()

    def add_showcase(self):
        """Real, photographed items from showcase.csv: the only live auctions, partway through their bidding."""
        if not self.a.showcase: return
        r = self.rng
        names = {c[0].lower(): i for i, c in enumerate(CATEGORIES)}
        with open(self.a.showcase, newline="", encoding="utf-8-sig") as f:
            rows = [row for row in csv.DictReader(f) if (row.get("title") or "").strip()]
        if not rows: sys.exit(f"{self.a.showcase} has no items.")
        for k, row in enumerate(rows):
            cat = names.get(row["category"].strip().lower())
            if cat is None:
                sys.exit(f"Row {k + 2}: unknown category '{row['category']}'. Use one of:\n  " + "\n  ".join(c[0] for c in CATEGORIES))
            name, _, med, _, pop, uplift = CATEGORIES[cat]
            cond = row.get("condition", "good").strip().lower().replace(" ", "_") or "good"
            if cond not in CONDITIONS: sys.exit(f"Row {k + 2}: condition must be one of {', '.join(CONDITIONS)}.")
            cost = int(round(float(row.get("cost_dollars") or 0) * 100))
            photo = (row.get("photo") or "").strip()
            photo_url = (photo if photo.startswith(("/", "http")) else f"/static/items/{photo}") if photo else None
            title, brand = row["title"].strip(), (row.get("brand") or "").strip() or None
            day = math.floor((self.NOW - r.uniform(1, 5) * DAY) / DAY)
            created = min(day * DAY + r.uniform(10 * HOUR, 17 * HOUR), self.NOW - 2 * HOUR)
            self.items.append([cat + 1, self.staff[0], title, brand, cond, cost, photo_url, "collected", created])
            self.details.append((row.get("description") or "").strip() or
                                f"{title}, {cond.replace('_', ' ')} condition. Pickup in store in New Brunswick within 3 days of winning.")
            base = cost * 1.10 if cost else med * 100 * .5
            opening = max(100, int(round(base / 50) * 50))
            value = opening * r.lognormal(math.log(1 + (uplift - 1) * .75) + .1, .25)
            start = created + r.uniform(5 * MIN, 30 * MIN)
            ends = (row.get("ends_in_days") or "").strip()
            if ends:
                end0 = math.floor((self.NOW + float(ends) * DAY) / DAY) * DAY + r.uniform(19 * HOUR, 21 * HOUR)
            else:
                end0 = self.schedule(start)
                while end0 < self.NOW + 6 * HOUR: end0 += DAY
            a = dict(item=len(self.items) - 1, start=start, end0=end0, opening=opening, value=value, pop=pop * 1.5,
                     relist_of=None, status=None, idx=len(self.auctions), showcase=True,
                     force=[self.demo_bidder] if r.random() < .45 else None)
            self.auctions.append(a)
            self.simulate(a)
        print(f"  showcase: {len(rows)} live auctions from {self.a.showcase}")

    def maybe_relist(self, a, p):
        """Relist once, at a lower opening price, 1–3 days after the close."""
        r = self.rng
        if a["relist_of"] is not None or r.random() >= p: return None
        start = math.floor(a["end"] / DAY + r.uniform(1, 3)) * DAY + r.uniform(10 * HOUR, 18 * HOUR)
        if start >= self.reg_limit: return None
        opening = max(100, int(round(a["opening"] * .8 / 50) * 50))
        b = self.new_auction(a["item"], start, opening, a["value"], a["pop"], relist_of=a["idx"])
        if not b["bids"] and b["end"] < self.NOW: b["status"] = "unsold"
        return b

    # ---------------------------------------------------------------- outcomes, in time order
    def deposit(self, user, amount):
        pct = .40 if self.no_shows[user] >= 1 else .20
        return min(amount, max(200, int(round(amount * pct))))

    def settle(self):
        r = self.rng
        self.pickups, self.offers = [], []
        heap = [(a["end"], a["idx"]) for a in self.auctions if a["bids"] and a["end"] <= self.NOW]
        heapq.heapify(heap)
        while heap:
            _, ai = heapq.heappop(heap)
            a = self.auctions[ai]
            w, final, _t = a["bids"][-1]
            self.win_count[w] += 1
            dep = self.deposit(w, final)
            due = a["end"] + 3 * DAY
            p = dict(auction=ai, buyer=w, offer=None, final=final, deposit=dep, due=due,
                     status="awaiting", completed=None, staff=None)
            self.pickups.append(p)
            a["status"] = "sold"
            if due > self.NOW: continue
            no_show = r.random() < self.u_noshow[w]
            # a third strike suspends the user; only allow it if they never bid again
            if no_show and self.no_shows[w] == 2 and self.last_bid[w] > due: no_show = False
            if not no_show:
                p["status"], p["completed"] = "picked_up", a["end"] + r.uniform(2 * HOUR, 70 * HOUR)
                p["staff"] = self.staff[r.integers(len(self.staff))]
                continue
            p["status"] = "no_show"
            self.no_shows[w] += 1
            if self.no_shows[w] >= 3: self.suspended_at[w] = due
            a["status"] = "forfeited"
            # the runner-up wins automatically at their last bid (no accept step); the offer row records it
            others = [(amt, u) for u, amt, _ in a["bids"] if u != w and u not in self.suspended_at]
            reassigned = False
            if others:
                amt, ru = max(others)
                self.offers.append(dict(auction=ai, user=ru, amount=amt, offered=due, expires=due, status="accepted"))
                self.win_count[ru] += 1
                p2 = dict(auction=ai, buyer=ru, offer=len(self.offers) - 1, final=amt, deposit=self.deposit(ru, amt),
                          due=due + 3 * DAY, status="awaiting", completed=None, staff=None)
                self.pickups.append(p2)
                a["status"] = "sold"
                reassigned = True
                if p2["due"] <= self.NOW:
                    ns2 = r.random() < self.u_noshow[ru]
                    if ns2 and self.no_shows[ru] == 2 and self.last_bid[ru] > p2["due"]: ns2 = False
                    if not ns2:
                        p2["status"], p2["completed"] = "picked_up", due + r.uniform(2 * HOUR, 70 * HOUR)
                        p2["staff"] = self.staff[r.integers(len(self.staff))]
                    else:                                                    # second no-show: back on the shelf
                        p2["status"] = "no_show"
                        self.no_shows[ru] += 1
                        if self.no_shows[ru] >= 3: self.suspended_at[ru] = p2["due"]
                        a["status"] = "forfeited"
                        reassigned = False
            if not reassigned:
                b = self.maybe_relist(a, .5)
                if b and b["bids"] and b["end"] <= self.NOW:
                    heapq.heappush(heap, (b["end"], b["idx"]))
        for a in self.auctions:
            if a["status"] is None:
                a["status"] = "open" if a["end"] > self.NOW else "unsold"

    # ---------------------------------------------------------------- wallets and ledger
    def money(self):
        r = self.rng
        n_users = len(self.users)
        held = np.zeros(n_users, dtype=np.int64)
        for a in self.auctions:                                              # live holds on leading bids
            if a["status"] == "open" and a["bids"]:
                u, amt, _ = a["bids"][-1]
                held[u] += self.deposit(u, amt)
        events = {}                                                          # user -> [(time, type, amount, auction)]
        for p in self.pickups:
            u = p["buyer"]
            if p["status"] == "awaiting":
                held[u] += p["deposit"]
            elif p["status"] == "picked_up":
                events.setdefault(u, []).append((p["completed"], "deposit_capture", -p["deposit"], p["auction"]))
                events.setdefault(u, []).append((p["completed"] + 1, "pickup_payment", -(p["final"] - p["deposit"]), p["auction"]))
            else:
                events.setdefault(u, []).append((p["due"], "forfeit", -p["deposit"], p["auction"]))
        first_bid = {}
        for a in self.auctions:
            for u, _, t in a["bids"]:
                if u not in first_bid or t < first_bid[u]: first_bid[u] = t
        self.ledger = []
        self.balance = np.zeros(n_users, dtype=np.int64)
        chunk = lambda x: int(math.ceil(x / 2500) * 2500)
        for u in set(first_bid) | set(events) | set(np.nonzero(held)[0].tolist()):
            ev = sorted(events.get(u, []))
            bal, last = 0, first_bid.get(u, ev[0][0] if ev else self.NOW) - r.uniform(5 * MIN, 2 * DAY)
            bal += int(r.choice([2500, 5000, 10000]))
            self.ledger.append((u, None, "topup", bal, max(last, self.u_signup[u] if u < self.n_bidders else 0)))
            for t, typ, amt, ai in ev:
                if bal + amt < 0:
                    top = chunk(-(bal + amt)) + int(r.choice([0, 2500, 5000]))
                    t_top = max(last + 1, t - r.uniform(MIN, DAY))
                    self.ledger.append((u, None, "topup", top, t_top)); bal += top
                bal += amt
                self.ledger.append((u, ai, typ, amt, t)); last = t
            if bal < held[u]:
                top = chunk(held[u] - bal)
                self.ledger.append((u, None, "topup", top, min(self.NOW - MIN, max(last + 1, self.NOW - r.uniform(HOUR, 3 * DAY)))))
                bal += top
            elif last < self.NOW - 180 * DAY and bal > held[u] and r.random() < .3:
                out, t_out = bal - held[u], last + r.uniform(DAY, 30 * DAY)
                self.ledger.append((u, None, "refund", -out, t_out)); bal -= out
            self.balance[u] = bal
        self.held = held

    # ---------------------------------------------------------------- watchlist
    def make_watchlist(self):
        r = self.rng
        self.watch = []
        for a in self.auctions:
            bidders = list({u for u, _, _ in a["bids"]})
            k = r.poisson(.25 + .2 * len(bidders) + .25 * a["pop"])
            if not k and not a.get("showcase"): continue
            chosen = set(u for u in bidders if r.random() < .45)
            if a.get("showcase"): chosen.add(self.demo_bidder)
            if len(chosen) < k:
                chosen |= set(self.pick_users(k - len(chosen), a["start"]).tolist())
            hi = min(a["end"], self.NOW)
            for u in chosen:
                self.watch.append((u, a["idx"], r.uniform(a["start"], hi)))

    # ---------------------------------------------------------------- rows for COPY, with final ids
    def rows(self):
        users = [(i + 1, role, nm, em.split("@")[0].replace(".", "_"), em, ph,
                  "suspended" if i in self.suspended_at else "active",
                  int(self.win_count[i]), int(self.no_shows[i]), self.ts(su))
                 for i, (role, nm, em, ph, su) in enumerate(self.users)]
        wallets = [(i + 1, int(self.balance[i]), int(self.held[i]), self.ts(self.NOW)) for i in range(len(self.users))]
        categories = [(i + 1, c[0]) for i, c in enumerate(CATEGORIES)]
        latest = {}
        for a in self.auctions:
            if a["item"] not in latest or a["start"] > latest[a["item"]]["start"]: latest[a["item"]] = a
        p_by_auction = {}
        for p in self.pickups: p_by_auction.setdefault(p["auction"], set()).add(p["status"])
        def item_status(i):
            a = latest.get(i)
            if a is None: return "new"
            if a["status"] in ("open", "scheduled"): return "live"
            if a["status"] == "sold":
                ps = p_by_auction.get(a["idx"], set())
                return "sold" if "picked_up" in ps else "awaiting_pickup"
            return "relist"                                                  # unsold or forfeited
        items = [(i + 1, c, s + 1, t, b, cond, cost, ph, src, item_status(i), self.ts(cr))
                 for i, (c, s, t, b, cond, cost, ph, src, cr) in enumerate(self.items)]
        details = [(i + 1, d) for i, d in enumerate(self.details)]
        order = sorted(range(len(self.auctions)), key=lambda i: self.auctions[i]["start"])
        aid = {old: new + 1 for new, old in enumerate(order)}
        auctions = []
        for old in order:
            a = self.auctions[old]
            last = a["bids"][-1] if a["bids"] else None
            auctions.append((aid[old], a["item"] + 1, aid[a["relist_of"]] if a["relist_of"] is not None else None,
                             a["opening"], increment(a["opening"]), self.ts(a["start"]), self.ts(a["end0"]),
                             self.ts(a["end"]), a["ext"], a["status"], last[1] if last else None,
                             last[0] + 1 if last else None, len(a["bids"])))
        # bids: ids follow the time they were placed, as they would in a live system
        flat = [(t, aid[a["idx"]], u + 1, amt) for a in self.auctions for u, amt, t in a["bids"]]
        flat.sort()
        bids = [(k + 1, ai, u, amt, self.ts(t)) for k, (t, ai, u, amt) in enumerate(flat)]
        watch = [(u + 1, aid[ai], self.ts(t)) for u, ai, t in self.watch]
        o_order = sorted(range(len(self.offers)), key=lambda i: self.offers[i]["offered"])
        oid = {old: new + 1 for new, old in enumerate(o_order)}
        offers = [(oid[i], aid[o["auction"]], o["user"] + 1, o["amount"], self.ts(o["offered"]), self.ts(o["expires"]), o["status"])
                  for i, o in ((i, self.offers[i]) for i in o_order)]
        p_order = sorted(self.pickups, key=lambda p: p["due"])
        pickups = [(k + 1, aid[p["auction"]], p["buyer"] + 1, oid[p["offer"]] if p["offer"] is not None else None,
                    p["final"], p["deposit"], self.ts(p["due"]), p["status"], self.ts(p["completed"]),
                    p["staff"] + 1 if p["staff"] is not None else None) for k, p in enumerate(p_order)]
        led = sorted(self.ledger, key=lambda e: e[4])
        ledger = [(k + 1, u + 1, aid[ai] if ai is not None else None, typ, amt, self.ts(t))
                  for k, (u, ai, typ, amt, t) in enumerate(led)]
        return [
            ("users", "user_id, role, full_name, username, email, password_hash, status, win_count, no_show_count, created_at", users),
            ("wallets", "user_id, balance_cents, held_cents, updated_at", wallets),
            ("categories", "category_id, name", categories),
            ("items", "item_id, category_id, listed_by, title, brand, item_condition, cost_cents, photo_url, data_source, item_status, created_at", items),
            ("item_details", "item_id, description", details),
            ("auctions", "auction_id, item_id, relist_of, opening_cents, min_increment_cents, start_at, original_end_at, end_at, "
                         "extension_count, status, current_high_cents, leader_id, bid_count", auctions),
            ("bids", "bid_id, auction_id, user_id, amount_cents, placed_at", bids),
            ("watchlist", "user_id, auction_id, added_at", watch),
            ("second_chance_offers", "offer_id, auction_id, user_id, amount_cents, offered_at, expires_at, status", offers),
            ("pickups", "pickup_id, auction_id, buyer_id, offer_id, final_cents, deposit_cents, due_at, status, completed_at, handled_by", pickups),
            ("wallet_ledger", "entry_id, user_id, auction_id, entry_type, amount_cents, created_at", ledger),
        ]

# --------------------------------------------------------------------------- loading
def copy_rows(cur, table, cols, rows):
    with cur.copy(f"COPY {table} ({cols}) FROM STDIN WITH (FORMAT csv)") as cp:
        for k in range(0, len(rows), 50000):
            buf = io.StringIO()
            w = csv.writer(buf)
            for row in rows[k:k + 50000]:
                w.writerow(["" if v is None else v for v in row])
            cp.write(buf.getvalue())

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dsn", default=os.environ.get("DATABASE_URL"))
    ap.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--years", type=float, default=3)
    ap.add_argument("--demo-password", default="Thrift-Demo-2026")
    ap.add_argument("--report", default="load_report.md")
    ap.add_argument("--showcase", help="CSV of real, photographed items to run as the only live auctions")
    ap.add_argument("--end-date", help='end the history at this local time, e.g. "2026-12-08 18:00" (default: now)')
    a = ap.parse_args()
    if not a.dsn: sys.exit("Set DATABASE_URL or pass --dsn.")
    timing, t0 = [], time.perf_counter()
    def step(name, fn):
        s = time.perf_counter(); out = fn(); timing.append((name, time.perf_counter() - s))
        print(f"  {name:<34} {timing[-1][1]:7.1f} s", flush=True); return out

    print(f"Generating (scale {a.scale}, seed {a.seed})")
    g = Generator(a)
    step("users", g.make_users)
    step("items", g.make_items)
    step("auctions and bids (simulation)", g.make_auctions)
    step("pickups, no-shows, offers", g.settle)
    step("wallets and ledger", g.money)
    step("watchlist", g.make_watchlist)
    tables = step("final ids and rows", g.rows)

    print("Loading")
    with psycopg.connect(a.dsn, autocommit=True) as conn, conn.cursor() as cur:
        step("create tables (schema.sql)", lambda: cur.execute((HERE / "schema.sql").read_text()))
        load_t = {}
        for table, cols, rows in tables:
            s = time.perf_counter()
            copy_rows(cur, table, cols, rows)
            load_t[table] = time.perf_counter() - s
            print(f"  COPY {table:<29} {load_t[table]:7.1f} s  ({len(rows):,} rows)", flush=True)
        timing.append(("COPY all tables", sum(load_t.values())))
        def reset_ids():
            for table, col in [("users", "user_id"), ("categories", "category_id"), ("items", "item_id"),
                               ("auctions", "auction_id"), ("bids", "bid_id"), ("second_chance_offers", "offer_id"),
                               ("pickups", "pickup_id"), ("wallet_ledger", "entry_id")]:
                cur.execute(f"SELECT setval(pg_get_serial_sequence('{table}', '{col}'), (SELECT max({col}) FROM {table}))")
        step("reset id sequences", reset_ids)
        step("foreign keys + indexes", lambda: cur.execute((HERE / "indexes.sql").read_text()))
        step("ANALYZE", lambda: cur.execute("ANALYZE"))
        total = time.perf_counter() - t0
        cur.execute("""
            SELECT c.relname, c.reltuples::bigint, pg_relation_size(c.oid), pg_indexes_size(c.oid), pg_total_relation_size(c.oid)
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'r' ORDER BY pg_total_relation_size(c.oid) DESC""")
        sizes = cur.fetchall()
        counts = {t: len(r) for t, _, r in tables}
        cur.execute("SELECT pg_database_size(current_database())")
        db_size = cur.fetchone()[0]

    mb = lambda b: f"{b / 1048576:,.1f} MB"
    lines = ["# Load report", "", f"Generated {datetime.now(NY):%Y-%m-%d %H:%M %Z} · scale {a.scale} · seed {a.seed}", "",
             "| Table | Rows | Table size | Index size | Total |", "|---|---:|---:|---:|---:|"]
    for name, _, tb, ib, tot in sizes:
        lines.append(f"| {name} | {counts.get(name, 0):,} | {mb(tb)} | {mb(ib)} | {mb(tot)} |")
    lines += ["", f"**Database size:** {mb(db_size)}", "", "| Step | Seconds |", "|---|---:|"]
    lines += [f"| {n} | {s:.1f} |" for n, s in timing]
    lines += [f"| **Total** | **{total:.1f}** |"]
    report = "\n".join(lines)
    print("\n" + report)
    pathlib.Path(a.report).write_text(report + "\n")
    print(f"\nDemo sign-ins (password: {a.demo_password}): bidder@demo.edu · staff@demo.edu · owner@demo.edu")

if __name__ == "__main__":
    main()
