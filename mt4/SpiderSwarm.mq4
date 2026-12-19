//+------------------------------------------------------------------+
//| SpiderSwarm.mq4                                                  |
//| Executor for the spider swarm. One EA per symbol/timeframe.      |
//|                                                                  |
//| Handshake with the local brain (all files live in MQL4\Files):   |
//|   bars_<SYM>_<TF>.csv      EA -> brain    (what the spiders read)|
//|   decision_<SYM>_<TF>.csv  brain -> EA    (the net's order)      |
//|   outcomes_<SYM>_<TF>.csv  EA -> brain    (realised P&L per trade)|
//|   journal_<SYM>_<TF>.csv   EA log                                |
//|                                                                  |
//| Only the 2 configured charts may trade. Every order carries a    |
//| stop-loss. The risk brake cannot be bypassed from the brain.     |
//+------------------------------------------------------------------+
#property strict
#property copyright "spider-swarm"

// ------------------------------------------------------------------ inputs
input string InAllowedSymbols  = "USOil";  // charts the swarm may trade (comma list)
input double InRiskPercent     = 1.0;             // % of equity risked per trade
input double InDailyLossPct    = 3.0;             // % daily loss -> pause for the day
input double InMaxDrawdownPct  = 15.0;            // % drawdown -> full halt
input int    InMaxTradesDay    = 50;             // scalper: many small trades a day (no £100 cap)
input int    InMaxOpen         = 2;
input int    InMaxSpreadPoints = 45;              // refuse wide-spread entries
input int    InDecisionAgeSec  = 120;             // ignore stale decisions
input bool   InAllowLive       = false;           // false = demo accounts only
input bool   InUsePending      = true;            // limit entry when the picture asks for a pullback
input int    InMagicBase       = 77000;
input bool   InShowPanel       = true;

// ------------------------------------------------------------------ state
int      g_magic = 0;
double   g_startEquity = 0.0;
double   g_dayStartEquity = 0.0;
double   g_peakEquity = 0.0;
datetime g_dayKey = 0;
bool     g_halted = false;
string   g_haltReason = "";
datetime g_lastBar = 0;
int      g_lastBrainRead = 0;
int      g_lastDecisionSeq = -1;
int      g_tradesToday = 0;
int      g_pendingSeq = 0;
string   g_prefix = "";

int      g_ticket = -1;
int      g_dir = 0;
double   g_entry = 0.0, g_sl = 0.0, g_tp = 0.0;
string   g_spider = "", g_pattern = "", g_sessions = "";

// ------------------------------------------------------------------ tiny helpers
void Log(string msg) { Print("[SpiderSwarm] ", _Symbol, " ", TFName(), " ", msg); }

string TFName()
{
   if(_Period == PERIOD_M1)  return "M1";
   if(_Period == PERIOD_M5)  return "M5";
   if(_Period == PERIOD_M15) return "M15";
   if(_Period == PERIOD_M30) return "M30";
   if(_Period == PERIOD_H1)  return "H1";
   return "X";
}

bool SymbolAllowed(string sym)
{
   string list[];
   int n = StringSplit(InAllowedSymbols, ',', list);
   for(int i = 0; i < n; i++)
   {
      string s = list[i];
      StringTrimLeft(s);
      StringTrimRight(s);
      if(StringLen(s) == 0) continue;
      if(StringCompare(s, sym, false) == 0) return true;
   }
   return false;
}

bool IsDemoAccount()
{
   return AccountInfoInteger(ACCOUNT_TRADE_MODE) == ACCOUNT_TRADE_MODE_DEMO;
}

void Journal(string kind, string text)
{
   int h = FileOpen(g_prefix + "journal.csv", FILE_READ | FILE_WRITE | FILE_CSV | FILE_ANSI, ',');
   if(h < 0) return;
   FileSeek(h, 0, SEEK_END);
   FileWrite(h, TimeToString(TimeCurrent(), TIME_DATE | TIME_SECONDS), kind, text);
   FileClose(h);
}

// ------------------------------------------------------------------ publish bars
void PublishBars()
{
   int count = MathMin(Bars, 400);
   if(count < 80) return;

   string mode = IsDemoAccount() ? "demo" : "live";
   string buf = "time,open,high,low,close,tick_volume,spread,equity,account_mode\n";
   for(int i = count - 1; i >= 0; i--)
   {
      buf += TimeToString(iTime(_Symbol, _Period, i), TIME_DATE | TIME_MINUTES) + ",";
      buf += DoubleToString(iOpen(_Symbol, _Period, i), Digits) + ",";
      buf += DoubleToString(iHigh(_Symbol, _Period, i), Digits) + ",";
      buf += DoubleToString(iLow(_Symbol, _Period, i), Digits) + ",";
      buf += DoubleToString(iClose(_Symbol, _Period, i), Digits) + ",";
      buf += IntegerToString(iVolume(_Symbol, _Period, i)) + ",";
      buf += IntegerToString((int)MarketInfo(_Symbol, MODE_SPREAD)) + ",";
      buf += DoubleToString(AccountEquity(), 2) + ",";
      buf += mode + "\n";
   }

   int h = FileOpen(g_prefix + "bars.csv", FILE_WRITE | FILE_CSV | FILE_ANSI, ',');
   if(h < 0) { Log("PUBLISH_FAIL err=" + IntegerToString(GetLastError())); return; }
   FileWriteString(h, buf);
   FileClose(h);
}

// ------------------------------------------------------------------ read the swarm's decision
struct Decision
{
   int    seq;
   int    direction;
   double entry;
   double stop;
   double target;
   double score;
   int    born;
   string spider;
   string pattern;
   string sessions;
   bool   ok;
};

bool ReadDecision(Decision &d)
{
   d.ok = false;
   if(!FileIsExist(g_prefix + "decision.csv")) return false;

   int h = FileOpen(g_prefix + "decision.csv", FILE_READ | FILE_CSV | FILE_ANSI, ',');
   if(h < 0) return false;

   string line = FileReadString(h);
   FileClose(h);
   if(StringLen(line) < 10) return false;

   string f[];
   int n = StringSplit(line, ',', f);
   if(n < 11) return false;

   // seq,symbol,tf,direction,entry,stop,target,spider,pattern,score,sessions,born
   if(StringCompare(f[1], _Symbol, false) != 0) return false;
   if(StringCompare(f[2], TFName(), false) != 0) return false;

   d.seq      = (int)StringToInteger(f[0]);
   d.direction= (int)StringToInteger(f[3]);
   d.entry    = StringToDouble(f[4]);
   d.stop     = StringToDouble(f[5]);
   d.target   = StringToDouble(f[6]);
   d.spider   = f[7];
   d.pattern  = f[8];
   d.score    = StringToDouble(f[9]);
   d.sessions = f[10];
   d.born     = n > 11 ? (int)StringToInteger(f[11]) : (int)TimeLocal();

   if(d.entry <= 0 || d.stop <= 0 || d.target <= 0) return false;
   if(d.direction != 1 && d.direction != -1) return false;

   int age = (int)TimeLocal() - d.born;
   if(age > InDecisionAgeSec || age < -300) return false;

   d.ok = true;
   return true;
}

// ------------------------------------------------------------------ report realised outcomes
bool AlreadyReported(int ticket)
{
   if(!FileIsExist(g_prefix + "reported.txt")) return false;
   int r = FileOpen(g_prefix + "reported.txt", FILE_READ | FILE_TXT | FILE_ANSI);
   if(r < 0) return false;
   bool found = false;
   string want = IntegerToString(ticket);
   while(!FileIsEnding(r))
   {
      if(FileReadString(r) == want) { found = true; break; }
   }
   FileClose(r);
   return found;
}

void MarkReported(int ticket)
{
   int w = FileOpen(g_prefix + "reported.txt", FILE_READ | FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(w < 0) return;
   FileSeek(w, 0, SEEK_END);
   FileWriteString(w, IntegerToString(ticket) + "\r\n");
   FileClose(w);
}

// The order comment carries "P42|Bullish Engulfing#seq" so an outcome can be
// traced back to the exact decision that produced it.
void ReportOutcome(int ticket, double profit, double lots, string spider, string pattern,
                   double openPrice, double closePrice, string sessions, string seqTag)
{
   if(AlreadyReported(ticket)) return;
   MarkReported(ticket);

   int h = FileOpen(g_prefix + "outcomes.csv", FILE_READ | FILE_WRITE | FILE_CSV | FILE_ANSI, ',');
   if(h < 0) return;
   FileSeek(h, 0, SEEK_END);
   FileWrite(h,
             IntegerToString(ticket),
             TimeToString(TimeCurrent(), TIME_DATE | TIME_SECONDS),
             spider, pattern, sessions, seqTag,
             DoubleToString(profit, 2),
             DoubleToString(lots, 2),
             DoubleToString(openPrice, Digits),
             DoubleToString(closePrice, Digits));
   FileClose(h);
}

// ------------------------------------------------------------------ risk brake
void RefreshDay()
{
   datetime key = (datetime)((long)TimeCurrent() / 86400 * 86400);
   if(key != g_dayKey)
   {
      g_dayKey = key;
      g_dayStartEquity = AccountEquity();
      g_tradesToday = 0;
      if(g_halted && g_haltReason == "DAILY_LOSS") g_halted = false;
   }
}

void CheckBrake()
{
   RefreshDay();

   double eq = AccountEquity();
   if(g_peakEquity <= 0 || eq > g_peakEquity) g_peakEquity = eq;
   if(g_startEquity <= 0) g_startEquity = eq;

   double ddPct = g_peakEquity > 0 ? (g_peakEquity - eq) / g_peakEquity * 100.0 : 0.0;
   if(!g_halted && ddPct >= InMaxDrawdownPct)
   {
      g_halted = true;
      g_haltReason = "MAX_DRAWDOWN";
      Alert("SWARM HALT ", _Symbol, ": drawdown ", DoubleToString(ddPct, 2), "%");
      Journal("BRAKE", g_haltReason);
   }

   double dayLoss = g_dayStartEquity > 0 ? (g_dayStartEquity - eq) / g_dayStartEquity * 100.0 : 0.0;
   if(!g_halted && dayLoss >= InDailyLossPct)
   {
      g_halted = true;
      g_haltReason = "DAILY_LOSS";
      Alert("SWARM PAUSE (today) ", _Symbol, ": daily loss ", DoubleToString(dayLoss, 2), "%");
      Journal("BRAKE", g_haltReason);
   }
}

int CountOurPositions()
{
   int n = 0;
   for(int i = OrdersTotal() - 1; i >= 0; i--)
   {
      if(!OrderSelect(i, SELECT_BY_POS, MODE_TRADES)) continue;
      if(OrderMagicNumber() != g_magic) continue;
      if(OrderSymbol() != _Symbol) continue;
      n++;
   }
   return n;
}

bool BrakeAllows(string &why)
{
   why = "";
   if(g_halted)                                      { why = g_haltReason; return false; }
   if(!InAllowLive && !IsDemoAccount())              { why = "LIVE_NOT_ALLOWED"; return false; }
   if(!IsTradeAllowed())                             { why = "TRADE_NOT_ALLOWED"; return false; }
   if(!IsExpertEnabled())                            { why = "EXPERT_DISABLED"; return false; }
   if((int)MarketInfo(_Symbol, MODE_SPREAD) > InMaxSpreadPoints) { why = "SPREAD_TOO_WIDE"; return false; }
   if(g_tradesToday >= InMaxTradesDay)               { why = "TRADE_LIMIT"; return false; }
   if(CountOurPositions() >= InMaxOpen)              { why = "POSITION_LIMIT"; return false; }
   if(iClose(_Symbol, _Period, 0) <= 0)              { why = "STALE_DATA"; return false; }
   return true;
}

double LotSize(double stopDistance)
{
   // money = 1% of CURRENT equity, but never less than the capital we protect
   double equity = AccountEquity();
   if(equity <= 0) return 0.0;

   // ---- the £200 / capital floor ---------------------------------------
   // We cap the money at risk so that a worst-case loss cannot wipe the
   // starting balance. Starting balance is what we protect first.
   double floor = g_startEquity * InMaxDrawdownPct / 100.0;   // = 30 on a 200 start
   double budget = equity * InRiskPercent / 100.0;            // 1% of current equity
   if(budget > floor) budget = floor;                          // never risk more than the floor

   double money = budget;
   if(money <= 0) return 0.0;

   double tickValue = MarketInfo(_Symbol, MODE_TICKVALUE);   // money per tick per 1.0 lot
   double tickSize  = MarketInfo(_Symbol, MODE_TICKSIZE);
   if(tickValue <= 0 || tickSize <= 0) return 0.0;
   if(stopDistance <= 0) return 0.0;

   double riskPerLot = stopDistance / tickSize * tickValue;
   if(riskPerLot <= 0) return 0.0;

   double lots = money / riskPerLot;

   double minLot = MarketInfo(_Symbol, MODE_MINLOT);
   double maxLot = MarketInfo(_Symbol, MODE_MAXLOT);
   double step   = MarketInfo(_Symbol, MODE_LOTSTEP);
   if(step <= 0) step = 0.01;

   lots = MathFloor(lots / step) * step;
   if(lots < minLot) lots = 0.0;                 // never pad up past the risk budget
   if(lots > maxLot) lots = maxLot;
   return lots;
}

// ------------------------------------------------------------------ scalper guards
// The trader wants turnover: quick in, quick out, never let a loser run.
// Two hard guards here on TOP of the broker stop-loss:
//   1. max adverse excursion: a trade may not move more than ~10% against it
//      (this is the "never allow any trade to hit more than 10% swing minus" rule)
//   2. kill-signal: a spider can ask for an early exit if it spots its own
//      pattern inverting — the EA reads the same decision.csv and if the new
//      direction is opposite, it closes the open trade instead of opening one.
double MaxAdversePoints()
{
   // 10% of entry price converted to points, so a trade can't run that far against us.
   double entry = g_entry;
   if(entry <= 0) return 0.0;
   double tenth = entry * 0.10 / Point;
   return tenth;
}

bool InAdverseExclusion(double price)
{
   // price has moved the wrong way beyond the 10% cap
   if(g_dir == 0) return false;
   double move = (price - g_entry) * g_dir;   // >0 favourable, <0 adverse
   return move < -MaxAdversePoints() * Point;
}

void CheckScalperExit()
{
   // Called on every tick. Uses Bid/Ask, which is what a real close would fill at.
   if(g_ticket < 0) return;
   double bid = MarketInfo(_Symbol, MODE_BID);
   double ask = MarketInfo(_Symbol, MODE_ASK);
   double price = (g_dir == 1) ? bid : ask;

   // 1) hard adverse cap: never let a losing trade run past ~10%
   if(InAdverseExclusion(price))
   {
      Journal("SCALP_CLOSE", "adverse cap <- " + g_spider);
      CloseTicket(g_ticket);
      return;
   }

   // 2) quick take-profit: for a scalper, hitting +1R fast is a good day.
   //    if profit >= 2% of equity we bank it and go again.
   double target = g_entry + (g_tp - g_entry) * 0.35;
   bool fastWin = (g_dir == 1 && bid >= target) || (g_dir == -1 && ask <= target);
   if(fastWin && MathAbs(AccountEquity() - g_dayStartEquity) > 0)
   {
      // only bank early if the move has already cleared spread by a comfortable margin
      double margin = MathAbs(price - g_entry) - MarketInfo(_Symbol, MODE_SPREAD) * Point;
      if(margin > 0.25 * (MathAbs(g_tp - g_entry)))
      {
         Journal("SCALP_CLOSE", "quick TP <- " + g_spider);
         CloseTicket(g_ticket);
      }
   }
}

bool CloseTicket(int ticket)
{
   if(!OrderSelect(ticket, SELECT_BY_TICKET)) return false;
   if(OrderCloseTime() != 0) return false;
   double lots = OrderLots();
   int err = OrderClose(ticket, lots,
                        (OrderType() == OP_BUY) ? MarketInfo(_Symbol, MODE_BID)
                                                : MarketInfo(_Symbol, MODE_ASK),
                        6, clrOrange);
   if(!err && GetLastError() != 0) return false;
   return true;
}

// a fresh decision pointing the opposite way is a kill-signal for our open trade
bool KillSignalOpposite(Decision &d)
{
   if(g_ticket < 0) return false;
   if(d.direction == 0) return false;
   return (g_dir == 1 && d.direction == -1) || (g_dir == -1 && d.direction == 1);
}

// ------------------------------------------------------------------ closed trades
// Order comments are "P42#1734567890" (spider id + decision seq), which is how
// an outcome gets matched back to the exact decision that produced it.
void ParseComment(string comment, string &spider, string &seq)
{
   spider = "unknown";
   seq = "";
   int hash = StringFind(comment, "#");
   if(hash < 0) return;
   spider = StringSubstr(comment, 0, hash);
   seq = StringSubstr(comment, hash + 1);
}

void SweepClosedOrders()
{
   for(int i = OrdersHistoryTotal() - 1; i >= 0; i--)
   {
      if(!OrderSelect(i, SELECT_BY_POS, MODE_HISTORY)) continue;
      if(OrderMagicNumber() != g_magic) continue;
      if(OrderSymbol() != _Symbol) continue;

      if(OrderType() > 1 && OrderCloseTime() == 0) continue;   // cancelled pending, nothing traded

      int ticket = OrderTicket();
      string spider, seq;
      ParseComment(OrderComment(), spider, seq);

      // the brain already knows which pattern this seq came from
      string sessions = (ticket == g_ticket) ? g_sessions : "";

      ReportOutcome(ticket, OrderProfit(), OrderLots(), spider, "",
                    OrderOpenPrice(), OrderClosePrice(), sessions, seq);

      if(ticket == g_ticket)
      {
         g_ticket = -1;
         g_spider = "";
         g_pattern = "";
         g_sessions = "";
      }
   }
}

// ------------------------------------------------------------------ execute
void Execute(Decision &d)
{
   g_pendingSeq = d.seq;

   string why;
   if(!BrakeAllows(why))
   {
      Journal("BLOCKED", why + " <- " + d.spider + "/" + d.pattern);
      return;
   }

   double stopDist = MathAbs(d.entry - d.stop);
   double lots = LotSize(stopDist);
   if(lots <= 0)
   {
      Journal("BLOCKED", "LOT_BELOW_MIN <- " + d.spider + "/" + d.pattern);
      return;
   }

   double minStopDist = MarketInfo(_Symbol, MODE_STOPLEVEL) * Point;

   double marketPrice = (d.direction == 1) ? MarketInfo(_Symbol, MODE_ASK) : MarketInfo(_Symbol, MODE_BID);
   double pullback = MathAbs(d.entry - marketPrice);

   bool pending = InUsePending && pullback > minStopDist;
   int  type    = d.direction == 1 ? (pending ? OP_BUYLIMIT : OP_BUY)
                                   : (pending ? OP_SELLLIMIT : OP_SELL);
   double price = pending ? d.entry : marketPrice;

   // market fill: keep the picture's risk geometry relative to the actual fill
   if(!pending)
   {
      double shift = price - d.entry;
      d.entry  = price;
      d.stop   = d.stop + shift;
      d.target = d.target + shift;
   }

   if(MathAbs(d.entry - d.stop) < minStopDist || MathAbs(d.target - d.entry) < minStopDist)
   {
      Journal("BLOCKED", "STOPS_TOO_CLOSE <- " + d.spider + "/" + d.pattern);
      return;
   }

   string comment = d.spider + "#" + IntegerToString(g_pendingSeq);
   if(StringLen(comment) > 26) comment = d.spider;

   RefreshDay();   // margin and equity are about to change
   int ticket = OrderSend(_Symbol, type, lots, NormalizeDouble(price, Digits), 6,
                          NormalizeDouble(d.stop, Digits), NormalizeDouble(d.target, Digits),
                          comment, g_magic, 0, clrDodgerBlue);

   if(ticket < 0)
   {
      int err = GetLastError();
      Journal("SEND_FAIL", "err=" + IntegerToString(err) + " " + d.spider + "/" + d.pattern);
      Log("OrderSend refused err=" + IntegerToString(err));
      return;
   }

   g_tradesToday++;
   g_lastDecisionSeq = d.seq;
   g_ticket   = ticket;
   g_dir      = d.direction;
   g_spider   = d.spider;
   g_pattern  = d.pattern;
   g_sessions = d.sessions;

   if(OrderSelect(ticket, SELECT_BY_TICKET))
   {
      g_entry = OrderOpenPrice();
      g_sl    = OrderStopLoss();
      g_tp    = OrderTakeProfit();
   }

   Journal("OPEN", d.spider + "|" + d.pattern + "|score=" + DoubleToString(d.score, 3) +
                   "|lots=" + DoubleToString(lots, 2) + "|sessions=" + d.sessions);
}

// ------------------------------------------------------------------ panel
void Panel(Decision &d, bool haveDecision)
{
   if(!InShowPanel) return;
   string txt = "SPIDER SWARM   " + _Symbol + " " + TFName() + "\n";
   txt += "mode: " + (IsDemoAccount() ? "DEMO" : "LIVE") + "   brain: " +
          (haveDecision ? "live" : "no fresh decision") + "\n";
   txt += "risk " + DoubleToString(InRiskPercent, 2) + "%  daily " + DoubleToString(InDailyLossPct, 1) +
          "%  dd " + DoubleToString(InMaxDrawdownPct, 1) + "%\n";
   txt += "trades today " + IntegerToString(g_tradesToday) + "/" + IntegerToString(InMaxTradesDay) +
          "   open " + IntegerToString(CountOurPositions()) + "/" + IntegerToString(InMaxOpen) + "\n";
   txt += "spread " + IntegerToString((int)MarketInfo(_Symbol, MODE_SPREAD)) + " pts\n";
   if(haveDecision)
      txt += "swarm: " + d.spider + " " + d.pattern + "  score " + DoubleToString(d.score, 3) +
             "\nsessions: " + d.sessions;
   if(g_ticket >= 0) txt += "\nposition #" + IntegerToString(g_ticket);
   if(g_halted) txt += "\nHALTED: " + g_haltReason;
   Comment(txt);
}

// ------------------------------------------------------------------ lifecycle
int OnInit()
{
   if(!SymbolAllowed(_Symbol))
   {
      Alert("SWARM REFUSED: ", _Symbol, " is not one of the 2 charts (", InAllowedSymbols, "). Remove this EA.");
      return INIT_FAILED;
   }
   if(_Period != PERIOD_M1 && _Period != PERIOD_M5 && _Period != PERIOD_M15 &&
      _Period != PERIOD_M30 && _Period != PERIOD_H1)
   {
      Alert("SWARM REFUSED: attach to M1, M5, M15, M30 or H1 only.");
      return INIT_FAILED;
   }

   g_magic  = InMagicBase + (int)_Period;
   g_prefix = "swarm_" + _Symbol + "_" + TFName() + "_";

   g_peakEquity     = AccountEquity();
   g_startEquity    = AccountEquity();
   g_dayStartEquity = AccountEquity();
   g_dayKey         = (datetime)((long)TimeCurrent() / 86400 * 86400);

   if(!InAllowLive && !IsDemoAccount())
      Alert("SWARM: live account detected but InAllowLive=false - no orders will be sent.");

   WriteHeaderIfNew(g_prefix + "outcomes.csv",
                    "ticket,closed_at,spider,pattern,sessions,seq,profit,lots,open_price,close_price");
   WriteHeaderIfNew(g_prefix + "journal.csv", "time,kind,text");

   Log("ready  magic=" + IntegerToString(g_magic) + "  files=" + g_prefix + "*");
   return INIT_SUCCEEDED;
}

void WriteHeaderIfNew(string name, string header)
{
   if(FileIsExist(name)) return;
   int h = FileOpen(name, FILE_WRITE | FILE_CSV | FILE_ANSI, ',');
   if(h < 0) return;
   FileWriteString(h, header + "\r\n");
   FileClose(h);
}

void OnDeinit(const int reason) { Comment(""); }

void OnTick()
{
   bool newBar = (iTime(_Symbol, _Period, 0) != g_lastBar);
   if(newBar)
   {
      g_lastBar = iTime(_Symbol, _Period, 0);
      SweepClosedOrders();
      PublishBars();
   }

   CheckBrake();

   // scalper guards run every tick: adverse cap, and bank quick wins
   CheckScalperExit();

   int now = (int)TimeLocal();
   if(newBar || now - g_lastBrainRead >= 1)
   {
      g_lastBrainRead = now;

      Decision d;
      bool have = ReadDecision(d);

      // kill-signal: a fresh decision pointing the other way closes our open trade
      if(have && d.seq != g_lastDecisionSeq && g_ticket >= 0)
      {
         if(d.direction == -g_dir && KillSignalOpposite(d))
         {
            Journal("SCALP_CLOSE", "kill-signal " + d.spider + "/" + d.pattern + " opposite " + g_spider);
            CloseTicket(g_ticket);
         }
      }

      if(have && d.seq != g_lastDecisionSeq)
      {
         if(CountOurPositions() == 0) Execute(d);
         else Journal("IGNORED", "busy <- " + d.spider + "/" + d.pattern);
      }

      if(g_ticket >= 0)
      {
         bool alive = false;
         for(int i = OrdersTotal() - 1; i >= 0; i--)
         {
            if(!OrderSelect(i, SELECT_BY_POS, MODE_TRADES)) continue;
            if(OrderTicket() == g_ticket) { alive = true; break; }
         }
         if(!alive)
         {
            SweepClosedOrders();
            g_ticket = -1;
            g_spider = "";
            g_pattern = "";
            g_sessions = "";
         }
      }

      Panel(d, have);
   }
}
//+------------------------------------------------------------------+
