"""
Kalshi 15-minute Bitcoin market trading strategy.
Places 48c limit orders on both YES and NO, cancels unfilled side.

REQUIRES: Kalshi API credentials (API key and private key file)

Setup:
1. Go to https://kalshi.com/account/api
2. Generate API key and download private key (.key file)
3. Set environment variables:
   - KALSHI_API_KEY=your-api-key-id
   - KALSHI_PRIVATE_KEY_PATH=path/to/your-key.key
"""

import os
import requests
import time
import json
import base64
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from cryptography.hazmat.primitives import serialization, hashes
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives.asymmetric import padding

# Load .env file
load_dotenv()

# Kalshi API
KALSHI_API_URL = "https://api.elections.kalshi.com/trade-api/v2"

# Strategy config
LIMIT_PRICE = 0.48  # 48 cents
CONTRACTS = 62      # Number of contracts per side (~$30 per side at 48c)
ORDER_TIMEOUT = 35  # Cancel if not filled in 35 seconds


class KalshiBTCTrader:
    def __init__(self, api_key: str, private_key_path: str):
        """
        Initialize with Kalshi API credentials.
        
        Args:
            api_key: Your Kalshi API key ID
            private_key_path: Path to your private key file (.key)
        """
        self.api_key = api_key
        self.private_key = self._load_private_key(private_key_path)
        self.session = requests.Session()
        self.session.headers.update({
            "Content-Type": "application/json",
        })
    
    def _load_private_key(self, key_path: str):
        """Load RSA private key from file."""
        with open(key_path, "rb") as f:
            return serialization.load_pem_private_key(
                f.read(), 
                password=None, 
                backend=default_backend()
            )
    
    def _create_signature(self, timestamp: str, method: str, path: str):
        """Create RSA-PSS signature for request."""
        # Strip query parameters
        path_without_query = path.split('?')[0]
        message = f"{timestamp}{method}{path_without_query}".encode('utf-8')
        
        signature = self.private_key.sign(
            message,
            padding.PSS(
                mgf=padding.MGF1(hashes.SHA256()),
                salt_length=padding.PSS.DIGEST_LENGTH
            ),
            hashes.SHA256()
        )
        return base64.b64encode(signature).decode('utf-8')
    
    def _auth_headers(self, method: str, path: str):
        """Generate authentication headers."""
        timestamp = str(int(datetime.now().timestamp() * 1000))
        signature = self._create_signature(timestamp, method, path)
        
        return {
            "KALSHI-ACCESS-KEY": self.api_key,
            "KALSHI-ACCESS-SIGNATURE": signature,
            "KALSHI-ACCESS-TIMESTAMP": timestamp,
        }
    
    def _get(self, path: str, params: dict = None):
        """Make authenticated GET request."""
        full_path = f"/trade-api/v2{path}"
        headers = self._auth_headers("GET", full_path)
        
        resp = self.session.get(
            f"{KALSHI_API_URL}{path}",
            params=params,
            headers=headers,
            timeout=10
        )
        return resp
    
    def _post(self, path: str, data: dict):
        """Make authenticated POST request."""
        full_path = f"/trade-api/v2{path}"
        headers = self._auth_headers("POST", full_path)
        
        resp = self.session.post(
            f"{KALSHI_API_URL}{path}",
            json=data,
            headers=headers,
            timeout=10
        )
        return resp
    
    def _delete(self, path: str):
        """Make authenticated DELETE request."""
        full_path = f"/trade-api/v2{path}"
        headers = self._auth_headers("DELETE", full_path)
        
        resp = self.session.delete(
            f"{KALSHI_API_URL}{path}",
            headers=headers,
            timeout=10
        )
        return resp
    
    def get_balance(self):
        """Get account balance."""
        resp = self._get("/portfolio/balance")
        if resp.status_code == 200:
            data = resp.json()
            return data.get("balance", 0) / 100  # Convert cents to dollars
        return None
    
    def get_btc_15min_markets(self):
        """Find current 15-minute Bitcoin markets."""
        # The correct series is KXBTC15M
        resp = self._get("/markets", {"status": "open", "series_ticker": "KXBTC15M", "limit": 10})
        
        if resp.status_code == 200:
            markets = resp.json().get("markets", [])
            if markets:
                # Filter out old markets - only keep markets closing more than 10 mins from now
                from datetime import timezone
                now_utc = datetime.now(timezone.utc)
                fresh_markets = []
                
                for m in markets:
                    close_time_str = m.get("close_time", "")
                    if close_time_str:
                        try:
                            close_time = datetime.fromisoformat(close_time_str.replace("Z", "+00:00"))
                            # Only include if closes more than 10 minutes from now
                            if close_time > now_utc + timedelta(minutes=10):
                                fresh_markets.append(m)
                        except:
                            pass
                
                return self._parse_markets(fresh_markets)
        
        return []
    
    def _parse_markets(self, markets):
        """Parse market data into standard format."""
        result = []
        for m in markets:
            result.append({
                "ticker": m.get("ticker"),
                "title": m.get("title"),
                "yes_ask": m.get("yes_ask"),
                "no_ask": m.get("no_ask"),
                "yes_bid": m.get("yes_bid"),
                "no_bid": m.get("no_bid"),
                "close_time": m.get("close_time"),
            })
        return result
    
    def place_order(self, ticker: str, side: str, price: float, count: int = 1):
        """
        Place a limit order.
        
        Args:
            ticker: Market ticker
            side: "yes" or "no"
            price: Limit price (0-1)
            count: Number of contracts
        
        Returns:
            Order ID if successful, None otherwise
        """
        # Kalshi uses cents (1-99)
        price_cents = int(price * 100)
        
        payload = {
            "ticker": ticker,
            "side": side,
            "type": "limit",
            "action": "buy",
            "count": count,
        }
        
        # Set price based on side
        if side == "yes":
            payload["yes_price"] = price_cents
        else:
            payload["no_price"] = price_cents
        
        resp = self._post("/portfolio/orders", payload)
        
        if resp.status_code in [200, 201]:
            order = resp.json().get("order", {})
            return order.get("order_id")
        else:
            print(f"Error placing order: {resp.status_code}")
            print(resp.text)
            return None
    
    def cancel_order(self, order_id: str):
        """Cancel an order by ID."""
        resp = self._delete(f"/portfolio/orders/{order_id}")
        return resp.status_code in [200, 204]
    
    def get_order_status(self, order_id: str):
        """Get order status."""
        resp = self._get(f"/portfolio/orders/{order_id}")
        
        if resp.status_code == 200:
            return resp.json().get("order", {})
        return None
    
    def get_open_orders(self):
        """Get all open orders."""
        resp = self._get("/portfolio/orders", {"status": "resting"})
        if resp.status_code == 200:
            return resp.json().get("orders", [])
        return []
    
    def run_strategy(self, ticker: str):
        """
        Run the 48c both-sides strategy on a market.
        
        1. Place 48c limit order on YES
        2. Place 48c limit order on NO
        3. Monitor for fills (max 20 seconds)
        4. Cancel unfilled side when one fills, or cancel both after timeout
        """
        print(f"\n{'='*60}")
        print(f"Running strategy on: {ticker}")
        print(f"Limit price: ${LIMIT_PRICE:.2f}")
        print(f"Timeout: {ORDER_TIMEOUT} seconds")
        print(f"{'='*60}")
        
        # Place both orders
        print("\nPlacing YES order...")
        yes_order_id = self.place_order(ticker, "yes", LIMIT_PRICE, CONTRACTS)
        if not yes_order_id:
            print("Failed to place YES order")
            return None
        print(f"  YES order ID: {yes_order_id}")
        
        print("Placing NO order...")
        no_order_id = self.place_order(ticker, "no", LIMIT_PRICE, CONTRACTS)
        if not no_order_id:
            print("Failed to place NO order, canceling YES...")
            self.cancel_order(yes_order_id)
            return None
        print(f"  NO order ID: {no_order_id}")
        
        # Monitor for fills with timeout
        print(f"\nMonitoring for fills ({ORDER_TIMEOUT}s timeout)...")
        start_time = time.time()
        
        while True:
            elapsed = time.time() - start_time
            
            # Check timeout
            if elapsed >= ORDER_TIMEOUT:
                print(f"\n*** TIMEOUT ({ORDER_TIMEOUT}s) - Canceling both orders ***")
                self.cancel_order(yes_order_id)
                self.cancel_order(no_order_id)
                return None
            
            yes_status = self.get_order_status(yes_order_id)
            no_status = self.get_order_status(no_order_id)
            
            yes_filled = yes_status and yes_status.get("status") == "filled"
            no_filled = no_status and no_status.get("status") == "filled"
            
            if yes_filled:
                print(f"\n*** YES ORDER FILLED ***")
                print(f"Canceling NO order...")
                self.cancel_order(no_order_id)
                print("Done!")
                return "yes"
            
            if no_filled:
                print(f"\n*** NO ORDER FILLED ***")
                print(f"Canceling YES order...")
                self.cancel_order(yes_order_id)
                print("Done!")
                return "no"
            
            # Check if orders are still open
            yes_open = yes_status and yes_status.get("status") in ["open", "resting"]
            no_open = no_status and no_status.get("status") in ["open", "resting"]
            
            if not yes_open and not no_open:
                print("\nBoth orders closed without fill")
                return None
            
            remaining = int(ORDER_TIMEOUT - elapsed)
            print(f"\r  Waiting... {remaining}s remaining", end="", flush=True)
            time.sleep(0.5)
    
    def get_upcoming_btc_markets(self):
        """Get BTC markets sorted by close time (soonest first)."""
        markets = self.get_btc_15min_markets()
        
        # Parse close times and sort
        for m in markets:
            close_time = m.get("close_time")
            if close_time:
                try:
                    m["_close_dt"] = datetime.fromisoformat(close_time.replace("Z", "+00:00"))
                except:
                    m["_close_dt"] = None
        
        # Sort by close time
        markets = [m for m in markets if m.get("_close_dt")]
        markets.sort(key=lambda x: x["_close_dt"])
        
        return markets
    
    def wait_for_next_15min(self):
        """Wait until the next 15-minute mark (00, 15, 30, 45)."""
        now = datetime.now()
        minute = now.minute
        second = now.second
        
        # Find next 15-minute mark
        next_mark = ((minute // 15) + 1) * 15
        if next_mark >= 60:
            next_mark = 0
            wait_minutes = 60 - minute - 1
            wait_seconds = 60 - second
        else:
            wait_minutes = next_mark - minute - 1
            wait_seconds = 60 - second
        
        total_wait = wait_minutes * 60 + wait_seconds
        
        next_time = now.replace(minute=next_mark % 60, second=0, microsecond=0)
        if next_mark == 0:
            # Next hour
            next_time = next_time.replace(hour=(now.hour + 1) % 24)
        
        return total_wait, next_time
    
    def continuous_monitor(self):
        """
        Monitor and trade BTC 15-min markets at each 15-minute interval.
        
        - Waits until :00, :15, :30, :45
        - Continuously tries to fetch market AND place orders until :20
        - Cancels after 20 seconds if not filled
        """
        bet_size = CONTRACTS * LIMIT_PRICE
        print("\n" + "=" * 60)
        print("BTC 15-MIN AUTO-TRADER")
        print("=" * 60)
        print(f"Bet size: ${bet_size:.2f} per side ({CONTRACTS} contracts @ ${LIMIT_PRICE:.2f})")
        print(f"Retry/cancel window: {ORDER_TIMEOUT} seconds")
        print("Trades at: :00, :15, :30, :45")
        print("Press Ctrl+C to stop\n")
        
        traded_tickers = set()
        
        while True:
            try:
                # Wait for next 15-minute mark
                wait_time, next_time = self.wait_for_next_15min()
                print(f"[{datetime.now().strftime('%H:%M:%S')}] Next trade at {next_time.strftime('%H:%M:%S')} (waiting {wait_time}s)")
                
                # Wait, but check every second so we can catch Ctrl+C
                for _ in range(wait_time):
                    time.sleep(1)
                
                # Retry window: keep trying until :35 of this interval
                retry_start = time.time()
                retry_duration = 35  # seconds
                order_placed = False
                
                print(f"\n[{datetime.now().strftime('%H:%M:%S')}] Starting retry window ({retry_duration}s)...")
                
                while time.time() - retry_start < retry_duration and not order_placed:
                    elapsed = int(time.time() - retry_start)
                    
                    # Fetch current BTC 15-min market
                    markets = self.get_btc_15min_markets()
                    
                    if not markets:
                        print(f"\r  [{elapsed}s] No BTC markets found, retrying...", end="", flush=True)
                        time.sleep(0.5)
                        continue
                    
                    # Find the current/next market we haven't traded
                    market = None
                    for m in markets:
                        if m["ticker"] not in traded_tickers:
                            market = m
                            break
                    
                    if not market:
                        print(f"\r  [{elapsed}s] No new markets to trade, retrying...", end="", flush=True)
                        time.sleep(0.5)
                        continue
                    
                    # Found a market - try to place orders
                    ticker = market["ticker"]
                    print(f"\n  [{elapsed}s] Found market: {ticker}")
                    print(f"  Title: {market['title']}")
                    
                    # Try to place both orders
                    print(f"  Placing YES order at ${LIMIT_PRICE:.2f}...")
                    yes_order_id = self.place_order(ticker, "yes", LIMIT_PRICE, CONTRACTS)
                    
                    if not yes_order_id:
                        print(f"  Failed to place YES order, retrying...")
                        time.sleep(0.5)
                        continue
                    
                    print(f"  YES order ID: {yes_order_id}")
                    
                    print(f"  Placing NO order at ${LIMIT_PRICE:.2f}...")
                    no_order_id = self.place_order(ticker, "no", LIMIT_PRICE, CONTRACTS)
                    
                    if not no_order_id:
                        print(f"  Failed to place NO order, canceling YES...")
                        self.cancel_order(yes_order_id)
                        time.sleep(0.5)
                        continue
                    
                    print(f"  NO order ID: {no_order_id}")
                    order_placed = True
                    traded_tickers.add(ticker)
                    
                    # Now monitor for fills with remaining time
                    remaining_time = retry_duration - (time.time() - retry_start)
                    print(f"\n  Monitoring for fills ({int(remaining_time)}s remaining)...")
                    
                    fill_start = time.time()
                    result = None
                    
                    while time.time() - fill_start < remaining_time:
                        yes_status = self.get_order_status(yes_order_id)
                        no_status = self.get_order_status(no_order_id)
                        
                        yes_filled = yes_status and yes_status.get("status") == "executed"
                        no_filled = no_status and no_status.get("status") == "executed"
                        
                        if yes_filled and no_filled:
                            # Both filled - this shouldn't happen but handle it
                            print(f"\n  *** BOTH ORDERS FILLED ***")
                            result = "both"
                            break
                        
                        if yes_filled:
                            print(f"\n  *** YES ORDER FILLED - canceling NO ***")
                            self.cancel_order(no_order_id)
                            result = "yes"
                            break
                        
                        if no_filled:
                            print(f"\n  *** NO ORDER FILLED - canceling YES ***")
                            self.cancel_order(yes_order_id)
                            result = "no"
                            break
                        
                        time.sleep(0.1)  # Poll faster (100ms instead of 500ms)
                    
                    if not result:
                        print(f"\n  Timeout - canceling both orders...")
                        self.cancel_order(yes_order_id)
                        self.cancel_order(no_order_id)
                    else:
                        print(f"  Result: Filled on {result.upper()}")
                
                if not order_placed:
                    print(f"\n  Retry window expired - could not place orders")
                
            except KeyboardInterrupt:
                print("\n\nStopping...")
                break
            except Exception as e:
                print(f"\nError: {e}")
                import traceback
                traceback.print_exc()
                time.sleep(5)


def main():
    print("=" * 60)
    print("KALSHI BTC 15-MIN AUTO-TRADER")
    print("=" * 60)
    print("""
Strategy: 
  - Wait for each 15-minute mark (:00, :15, :30, :45)
  - Place 48c limit orders on both YES and NO
  - Cancel unfilled side when one fills
  - Cancel both if not filled within 20 seconds
""")
    
    # Check for credentials
    api_key = os.environ.get("KALSHI_API_KEY", "")
    private_key_path = os.environ.get("KALSHI_PRIVATE_KEY_PATH", "")
    
    if not api_key or not private_key_path:
        print("ERROR: Missing credentials.")
        print("\nSet in .env file:")
        print("  KALSHI_API_KEY=your-api-key-id")
        print("  KALSHI_PRIVATE_KEY_PATH=C:\\path\\to\\your-key.pem")
        return
    
    if not Path(private_key_path).exists():
        print(f"ERROR: Private key file not found: {private_key_path}")
        return
    
    trader = KalshiBTCTrader(api_key, private_key_path)
    
    # Check balance
    print("Checking account balance...")
    balance = trader.get_balance()
    if balance is not None:
        print(f"  Balance: ${balance:.2f}")
    else:
        print("  Could not fetch balance (check credentials)")
        return
    
    # Start auto-trading
    trader.continuous_monitor()


if __name__ == "__main__":
    main()
