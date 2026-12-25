"""Private test harness with the organizer's real client, simulated orders and scripted websocket."""
import sys,httpx,json,time,math,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import muni21_v4 as b
import muniquant_replay as oracle
archive=Path.home()/'Downloads'/b.ARCHIVE
package=b.official(archive)
prices,news=b.read(archive)
def event(s,score=.81):
 return dict(category="TRADE_POLICY",sentiment="negative",window="after_close",strength=score,
 timestamp=b.bar(b.START,s)[:10]+" 21:04",tradable_from_bar=b.bar(b.START,s+1))
def tick(s,score=.81):
 return dict(type="tick",round='r1',step=s,mid=2864.5-s*.5,seq=s+1,state='running',
             qualifier=dict(bar=b.bar(b.START,s),next_bar=b.bar(b.START,s+1)),news=[event(s,score)] if s%12==11 else [])
class Mock:
 def __init__(self):
  self.cash=b.Paper();self.cash.mid=2500;self.ids=[];self.extra=0
  self.faults=[];self.team=0;self.step=-1;self.ordersteps=[];self.recover=[]
 def handle(self,req):
  assert req.headers['X-API-Key']=='test'
  if req.url.path=='/account':
   a=self.cash.account()
   a['position']+=self.team
   return httpx.Response(200,json=a)
  if req.url.path=='/ticks':
   return httpx.Response(200,json=dict(seq=self.recover[-1]['seq'],round='r1',reset=False,ticks=self.recover))
  assert req.url.path=='/orders',req.url.path
  d=json.loads(req.content);assert d['type']=='market';assert d['request_id'] not in self.ids
  self.ids.append(d['request_id'])
  self.ordersteps.append(self.step)
  fault=self.faults.pop(0) if self.faults else None
  if fault in (429,422):return httpx.Response(fault,json={'detail':'refused'},headers={'Retry-After':'2'})
  result=self.cash.order(d['side'],1 if fault=='partial' else d['qty'])
  if fault=='lost':raise httpx.ReadTimeout('missing answer')
  if fault=='unknown':result={}
  return httpx.Response(200,json=result)
 def client(self,connect=None):
  transport=httpx.MockTransport(self.handle)
  http=httpx.Client(transport=transport,base_url='https://example.invalid')
  return package.Client('https://example.invalid','test',retries=0,http=http,connect=connect,sleep=lambda _:None)
class Cases(unittest.TestCase):
 def setUp(self):
  self.m=Mock();self.t=0;self.ex=b.Execution(self.m.client(),12,now=lambda:self.t)
 def sync(self,tm,fresh=True):
  self.t=tm;self.ex.sync(int(tm*2),2500,lambda:fresh)
 def test_limits(self):
  self.ex.plan(0,.75,'test',None);self.sync(0);self.assertEqual(11,self.m.cash.pos)
  self.ex.plan(1,-.75,'test',None);self.sync(.5);self.assertEqual(len(self.m.ids),5)
  self.sync(1.1);self.assertLess(self.m.cash.pos,0)
  self.assertTrue(all(q<=5 for _,q in self.m.cash.orders))
 def test_lost_response(self):
  self.m.faults=['lost'];self.ex.plan(0,.6,'test',None);self.sync(0)
  self.assertEqual(5,self.m.cash.pos);self.assertTrue(self.ex.uncertain)
  for t in range(1,8): self.sync(t*.5)
  self.assertEqual(self.m.cash.orders,[('buy',5),('sell',5)])
  self.assertEqual(self.m.cash.pos,0)
 def test_stale(self):
  self.ex.plan(0,.5,'test',None);self.sync(0,False);self.sync(1.1)
  self.assertEqual(self.m.cash.orders,[])
 def test_shared(self):
  self.m.team=3;self.ex.plan(0,.6,'test',None);self.sync(0)
  self.assertEqual([],self.m.cash.orders)
  self.m.cash.pos=4;self.ex.plan(4,0.,'exit',None);self.sync(2)
  self.assertEqual([('sell',4)],self.m.cash.orders)
 def test_rate(self):
  self.m.faults=[429];self.ex.plan(0,-.5,'test',None);self.sync(0);self.sync(1.1)
  self.assertEqual(1,len(self.m.ids));self.sync(2.1);self.assertFalse(self.m.cash.pos)
 def test_partial(self):
  for f in ['partial','unknown']:
   self.setUp();self.m.faults=[f];self.ex.plan(0,-.5,'test',None);self.sync(0);self.sync(.5)
   self.assertEqual(-8,self.m.cash.pos)
 def test_exit_reject(self):
  self.m.cash.pos=4;self.m.faults=[422];self.ex.plan(0,0.,'exit',None)
  self.sync(0);self.assertTrue(self.ex.pending);self.sync(2);self.assertEqual(0,self.m.cash.pos)
 def test_event(self):
  for score,want in [(.59,1),(.6,-1),(.99,-1),(None,0),('nan',0)]:
   state=b.Strategy(prices,b.START)
   for s in range(24):
    m=tick(s,score if s==11 else .13)
    m['news']*=2
    decision=state.decision(m)
    self.assertIsNone(state.decision(m))
   self.assertEqual(want,0 if not decision[0] else math.copysign(1,decision[0]))
 def test_bad_date(self):
  st=b.Strategy(prices,b.START)
  m=tick(0);m['qualifier']['bar']='2026-12-22 08:00'
  with self.assertRaises(ValueError):st.decision(m)
 def test_coverage(self):
  for bad in ['empty','missing','misaligned','gap','no clock']:
   state=b.Strategy(prices,b.START)
   for s in range(24):
    m=tick(s)
    if s==11:
     if bad=='empty':m['news']=[]
     elif bad=='missing':m.pop('news')
     elif bad=='misaligned':m['news'][0]['tradable_from_bar']='2026-12-25 08:00'
     elif bad=='gap':continue
     else:m.pop('qualifier')
    decision=state.decision(m)
   self.assertEqual(0,decision[0])
 def test_compare(self):
  data=oracle.read(archive)
  for ext in (True,False):
   for start in oracle.FOLDS:
    expected=oracle.run(data,start,'Extended' if ext else 'Core',cap=12)
    got=b.offline(prices,news,start,.5,ext,12)
    for k,v in [('net','return_pct'),('proxy','session_proxy'),('dd','dd_pct'),('fees','cost_usd'),('trades','trades')]:
     self.assertAlmostEqual(got[k],expected[v],places=7)
 def test_feed(self):
  # Reconnect at the first close with a recovered policy story, again when a close was missed.
  # First week's trade enters short Wed, goes flat at the next available live tick after a missed exit.
  m=self.m
  def frames():
   yield dict(type='snapshot',state='ready',seq=0,round='r1')
   for s in range(60):
    if s in [11,35]:
     g=tick(s);g.pop('qualifier')
     m.recover=[g];yield None
     yield dict(type='hello',seq=s+1,round='r1',state='running')
    else:
     x=tick(s,.25 if s==23 else .8)
     m.step=s;m.cash.mid=x['mid'];yield x
   yield dict(type='finished')
  stream=frames()
  class FakeWS:
   def send(self,x):assert json.loads(x)['type']=='auth'
   def recv(self,timeout):
    time.sleep(.01)
    msg=next(stream)
    if msg is None:raise OSError('disconnect')
    return json.dumps(msg)
   def close(self):pass
  logs=[]
  b.consume(m.client(lambda _:FakeWS()),prices,.50,False,12,lambda x,**k:logs.append((x,k)))
  self.assertTrue(m.ordersteps)
  self.assertEqual(set(m.ordersteps),{23,36})
  self.assertEqual(m.cash.orders[0][0],'sell')
  self.assertEqual(m.cash.pos,0)
  self.assertEqual([x for x,t in logs].count('reconnecting'),2)
 def test_balanced(self):
  import statistics
  data=oracle.read(archive)
  q=oracle.target
  def ref(t,px,events,scale,*args):
   orig=q(t,px,events,scale,*args)
   if t%5==3 and events[t-1]<.6 and px[t-1][-1]>px[t-1][0]:
    orig=.25*scale[t]
   return orig - max(orig,0)*max(0,1-scale[t])/2
  oracle.target=ref
  try:
   for start in oracle.FOLDS:
    for delay,fee in [(0,2.5),(1,5)]:
     expected=oracle.run(data,start,cap=12,delay=delay,fee=fee)
     got=b.offline(prices,news,start,.5,'balanced',12,delay,fee/10000)
     for k,v in [('net','return_pct'),('proxy','session_proxy'),('dd','dd_pct'),('fees','cost_usd'),('trades','trades')]:
      self.assertAlmostEqual(got[k],expected[v],places=7)
  finally:oracle.target=q
 def test_thu(self):
  for score in (.58,.60):
   for move in (-1,0,1):
    got=b.signal(3,score,move,[35]*5,.5,'balanced')
    expected=0
    if score<.6 and move>0:expected=.25*130/(35*math.sqrt(12))
    if score>=.6 and move<0:expected=-.5*130/(35*math.sqrt(12))
    self.assertAlmostEqual(got,expected)
    self.assertEqual(b.signal(4,score,move,[35]*5,.5,'balanced'),0)
 def test_backfill(self):
  state=b.Strategy(prices,b.START,.5,'balanced')
  m=self.m;m.recover=[tick(s) for s in range(26)]
  self.assertTrue(b.backfill(state,m.client(),tick(22)))
  self.assertEqual(state.last,21)
  self.assertEqual(state.news,{0:.81})
  self.assertEqual(m.ordersteps,[])
  self.assertEqual(state.decision(tick(22)),None)
  self.assertLess(state.decision(tick(23))[0],0)
 def test_backfill_gap(self):
  m=self.m
  for bad in ('wrong','gap','dupe'):
   state=b.Strategy(prices,b.START)
   m.recover=[tick(s) for s in range(23)]
   if bad=='wrong':m.recover[15]['round']='other'
   elif bad=='gap':m.recover.pop(9)
   else:m.recover.append(tick(8))
   self.assertFalse(b.backfill(state,m.client(),tick(23)))
   self.assertEqual(state.last,-1)
   self.assertEqual(state.decision(tick(23))[0],0)
 def test_slow_chain(self):
  # Confirm the next actual live tick before sending a remaining order.
  for allow in (False,True):
   self.setUp();self.ex.warm(22,2500);self.t=.5;self.ex.plan(23,.5,'enter',.15)
   self.ex.sync(23,2500,lambda:len(self.m.ids)==0,None,lambda:allow)
   self.assertEqual(self.m.cash.pos,7 if allow else 5)
 def test_follow(self):
  feed=b.Feed(None);feed.last=24;feed.alive=True
  tm=time.monotonic();feed.latest=tick(24),tm,1;feed.epoch=1
  self.assertTrue(feed.follow(23,tm-.5,1))
  self.assertFalse(feed.follow(23,tm-.5,0))
  self.assertFalse(feed.follow(23,tm-1.,1))
  feed.latest=tick(25),tm,1;self.assertFalse(feed.follow(23,tm-.5,1))
  feed.latest=tick(24),tm,1;feed.final=True
  self.assertFalse(feed.follow(23,tm-.5,1))
 def test_teamkey(self):
  with self.assertRaises(b.BotCheck):b.holdings({'position':1,'equity':1000000})
 def test_measured_warmup(self):
  for rtt in [.45,.50,.60,.80,1.1]:
   self.setUp()
   class Account:
    def account(inner):
     self.t+=rtt
     return self.m.cash.account()
    def order(inner,side,qty):
     self.t+=rtt
     return self.m.cash.order(side,qty)
   self.ex.c=Account()
   self.ex.warm(22,2500);self.t=max(.5,self.t)
   self.ex.plan(23,.50,'enter',.1)
   self.ex.sync(23,2500,lambda:self.t<.949,None,lambda:1.<=self.t<1.44)
   if rtt<.86:self.assertGreater(self.m.cash.pos,0)
   else:self.assertEqual(self.m.cash.pos,0)


 def test_prewarm(self):
  self.assertTrue(self.ex.warm_due(21))
  self.ex.warm(21,2500);self.assertFalse(self.ex.warm_due(22))
  self.ex.plan(23,.5,'enter',0)
  self.assertFalse(self.ex.warm_due(22))
  self.ex.sync(23,2500,lambda:True)
  self.assertFalse(self.ex.warm_due(33));self.assertTrue(self.ex.warm_due(34))
 def test_expired_warm(self):
  self.ex.warm(21,2500);self.t=1.5
  self.m.team=4
  self.ex.plan(23,.5,'enter',0);self.ex.sync(23,2500,lambda:True)
  self.assertEqual(self.m.cash.orders,[])
 def test_reversal_late(self):
  self.m.cash.pos=12
  self.ex.plan(35,-.5,'short',.7)
  self.ex.sync(35,2500,lambda:len(self.m.ids)<1,lambda:True,lambda:False)
  self.assertEqual(self.m.cash.pos,0)
  self.assertEqual([('sell',5),('sell',5),('sell',2)],self.m.cash.orders)
  self.assertFalse(self.ex.pending)
 def test_reversal_disconnected(self):
  self.m.cash.pos=12
  self.ex.plan(35,-.5,'short',.7)
  self.ex.sync(35,2500,lambda:len(self.m.ids)<1,lambda:False,lambda:False)
  self.assertEqual(self.m.cash.pos,7)
  self.ex.sync(38,2500,lambda:True)
  self.assertEqual(self.m.cash.pos,0)
 def test_recovered_entry(self):
  for mode in ['one','two','different','no_news']:
   self.setUp()
   m=self.m
   def frames():
    yield dict(type='snapshot',state='ready',seq=0,round='r1')
    for s in range(42):
     if s==23:
      g=tick(s,.2);g.pop('qualifier')
      m.recover=[g]
      if mode=='two':m.recover.append(tick(24))
      yield None
      yield dict(type='hello',seq=s+1,round='r1',state='running')
     else:
      x=tick(s)
      if mode=='different' and s>=24:x['round']='r2'
      if mode=='no_news' and s==11:x['news']=[]
      m.step=s;m.cash.mid=x['mid'];yield x
    yield dict(type='finished')
   stream=frames()
   class FakeWS:
    def send(self,x):assert json.loads(x)['type']=='auth'
    def recv(self,timeout):
     time.sleep(.009);msg=next(stream)
     if msg is None:raise OSError('test dropout')
     return json.dumps(msg)
    def close(self):pass
   logs=[]
   b.consume(m.client(lambda _:FakeWS()),prices,.50,'balanced',12,lambda x,**k:logs.append((x,k)))
   self.assertEqual(set(m.ordersteps),{24,35} if mode=='one' else set(),mode)
   self.assertEqual(m.cash.pos,0)

 def test_risk_limit(self):
  import muni21_v3 as old
  for wd in range(5):
   for score in [0,.599,.60,.9,None]:
    for move in [-1,0,1]:
     for vol in [15,35,40,60,120]:
      for style in [False,'balanced',True]:
       args=wd,score,move,[vol]*5,.5,style
       a=old.signal(*args);c=b.signal(*args)
       self.assertLessEqual(abs(c),abs(a))
       self.assertGreaterEqual(abs(c),abs(a)*.75-1e-10)
       if a<=0 or style!='balanced' or vol*math.sqrt(12)<=130:self.assertEqual(a,c)
if __name__=='__main__':unittest.main(verbosity=2)
