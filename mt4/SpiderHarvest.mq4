//+------------------------------------------------------------------+
//| SpiderHarvest.mq4                                                |
//| Dumps closed-bar OHLC history for the spider swarm into          |
//| MQL4\Files\spider\bars_<SYMBOL>_<TF>.csv                         |
//| Run as a SCRIPT: Navigator -> Scripts -> drag onto any chart.    |
//+------------------------------------------------------------------+
#property strict
#property script_show_inputs

input string InSymbols     = "XAUUSD,USOil";   // comma-separated, must match Market Watch
input string InTimeframes  = "1,5,15,30,60";   // minutes: 1 5 15 30 60
input int    InBars        = 200000;           // bars per symbol/timeframe
input bool   InListSymbols = false;            // true = only print Market Watch names, export nothing


int TimeframeFromCode(int code)
{
   if(code == 1)  return PERIOD_M1;
   if(code == 5)  return PERIOD_M5;
   if(code == 15) return PERIOD_M15;
   if(code == 30) return PERIOD_M30;
   if(code == 60) return PERIOD_H1;
   return -1;
}

string TimeframeLabel(int tf)
{
   if(tf == PERIOD_M1)  return "M1";
   if(tf == PERIOD_M5)  return "M5";
   if(tf == PERIOD_M15) return "M15";
   if(tf == PERIOD_M30) return "M30";
   if(tf == PERIOD_H1)  return "H1";
   return "X";
}

void ListMarketWatch()
{
   int n = SymbolsTotal(true);
   Print("--- Market Watch symbols (", n, ") ---");
   for(int i = 0; i < n; i++) Print("   ", SymbolName(i, true));
}

int OnStart()
{
   if(InListSymbols) { ListMarketWatch(); return 0; }


   string syms[], tfs[];
   int ns = StringSplit(InSymbols, ',', syms);
   int nt = StringSplit(InTimeframes, ',', tfs);
   if(ns <= 0 || nt <= 0) { Print("BAD_INPUT: nothing to export"); return 1; }

   for(int s = 0; s < ns; s++)
   {
      string sym = syms[s];
      StringTrimLeft(sym);  StringTrimRight(sym);
      if(StringLen(sym) == 0) continue;

      for(int t = 0; t < nt; t++)
      {
         int tf = TimeframeFromCode((int)StringToInteger(tfs[t]));
         if(tf < 0) { Print("BAD_TIMEFRAME: ", tfs[t]); continue; }

         int have = Bars(sym, tf);
         if(have <= 0)
         {
            Print("SYMBOL_NOT_FOUND: ", sym, " -- fix InSymbols to match Market Watch exactly");
            continue;
         }

         int count = MathMin(have, InBars);
         string fname = "bars_" + sym + "_" + TimeframeLabel(tf) + ".csv";
         int h = FileOpen(fname, FILE_WRITE | FILE_CSV | FILE_ANSI, ',');
         if(h < 0) { Print("OPEN_FAIL: ", fname, " err=", GetLastError()); continue; }

         FileWrite(h, "time", "open", "high", "low", "close", "tick_volume", "spread");
         // oldest first so the Python side reads top-down
         for(int i = count - 1; i >= 0; i--)
         {
            datetime tm = iTime(sym, tf, i);
            if(tm <= 0) continue;
            FileWrite(h, TimeToString(tm, TIME_DATE | TIME_MINUTES),
                         DoubleToString(iOpen(sym, tf, i), Digits),
                         DoubleToString(iHigh(sym, tf, i), Digits),
                         DoubleToString(iLow(sym, tf, i), Digits),
                         DoubleToString(iClose(sym, tf, i), Digits),
                         iVolume(sym, tf, i),
                         (int)MarketInfo(sym, MODE_SPREAD));
         }
         FileClose(h);
         Print("WROTE ", fname, "  bars=", count,
               "  from ", TimeToString(iTime(sym, tf, count - 1), TIME_DATE | TIME_MINUTES),
               "  to ",   TimeToString(iTime(sym, tf, 0), TIME_DATE | TIME_MINUTES));
      }
   }
   return 0;
}
//+------------------------------------------------------------------+
