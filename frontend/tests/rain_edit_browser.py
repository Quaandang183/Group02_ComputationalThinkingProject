"""Playwright against the actual HTML and JS, with local in-memory HTTP fixtures; no network."""
from pathlib import Path
import re, os
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright
root = Path(__file__).resolve().parents[1]
out = Path(os.environ.get("TRIPWISE_TEST_OUTPUT","test-artifacts"))
out.mkdir(exist_ok=True)
city="Đà Lạt"
def place(i,name):
    return dict(place_id=i,place_name=name,category='culture',opening_hours='08:00 - 21:00',estimated_cost=15000,is_indoor=True,address='Đà Lạt')
museum=place('indoor','Bảo tàng Lâm Đồng')
added=place('cafe','Bliss Coffee')
user=dict(user_id='u1',full_name='Test',email='test@example.org')
base='http://tripwise.test'
def scenario(pw):
    browser=pw.chromium.launch(executable_path=os.getenv('CHROME_PATH') or None)
    page=browser.new_page(viewport={'width':393,'height':852})
    page.set_default_timeout(5000)
    errors=[]
    page.on('pageerror',lambda err: (errors.append(str(err)),print('ERROR',err)))
    page.add_init_script("""localStorage.setItem('tripwise_token','mock-session');
        localStorage.setItem('tripwise_user',JSON.stringify({user_id:'u1',full_name:'Test'}));
        localStorage.setItem('tripwise_use_mock_api','false');
        localStorage.setItem('tripwise_api_base_url',location.origin);""")
    trip=dict(trip_id="trip-A",title="Đà Lạt · 3 ngày",start_date='2027-03-15',end_date='2027-03-17',destination=city,
        revision=8,status='ACTIVE',days=[dict(day_number=n,date=f'2027-03-{14+n}',items=[
            dict(**place(f'out{n}',name),item_id=f'item{n}',start_time=f'{h:02}:00',end_time=f'{h+1:02}:00')
        ]) for n,(name,h) in enumerate([('Đồi thông',10),('Vườn hoa',13),('Hồ Xuân Hương',16)],1)])
    writes=[]
    state={'rain':True,'disconnect':False}
    def handler(route):
        req=route.request
        u=urlparse(req.url)
        path=u.path
        if u.netloc!='tripwise.test':return route.abort()
        if path.startswith('/api/'):
            response={}
            if path.endswith('/me'):response=user
            if path.endswith('/notifications'):response={'notifications':[]}
            if path.endswith('/explore'):response={'places':[added],'destination':city,'total':1}
            if path.endswith('/trips/trip-A'):response=trip
            if path.endswith('/rain-options'):
                records=[]
                for d in trip['days']:
                    orig=d['items'][0]
                    if orig['place_id']=='indoor' or not state['rain']:continue
                    records.append(dict(date=d['date'],day_number=d['day_number'],
                        forecast=dict(available=True,rain_probability_percent=85,date=d['date']),
                        options=[dict(**orig,samples=[dict(time=orig['start_time'],percent=85)],alternative=museum)]))
                response=dict(trip_id='trip-A',revision=trip['revision'],days=records)
            if path.endswith('manual-edit'):
                assert req.method=='PUT'
                b=req.post_data_json
                assert b['expected_revision']==trip['revision']
                writes.append(b)
                for d,sub in zip(trip['days'],b['days']):
                    lookup={i['place_id']:i for i in d['items']}
                    lookup.update(indoor=museum,cafe=added)
                    d['items']=[{**lookup[i['place_id']], 'item_id':'new-id',**i} for i in sub['items']]
                trip['revision']+=1
                if state['disconnect']:return route.abort()
                response={'saved':True,'updated_trip':trip}
            return route.fulfill(json=response)
        f=root/path.lstrip('/')
        if not f.is_file():return route.fulfill(status=404,body='')
        if path.endswith('.js'):
            s=f.read_text(encoding='utf-8')
            s=re.sub(r"import (\w+) from '([^']+\.svg)';",r"const \1='\2';",s)
            s=s.replace("import QRCode from 'qrcode';","const QRCode={};")
            return route.fulfill(content_type='application/javascript',body=s)
        return route.fulfill(path=f)
    page.route('**/*',handler)
    start=base+'/src/screens/trip/itinerary.html?trip_id=trip-A&day=2'
    page.goto(start)
    page.locator('#btnAiPillGreen').click()
    assert page.locator('#rainBody section').count()==3 and len(writes)==0
    assert '16/03/2027' in page.locator('#rainBody h3').first.inner_text()
    assert all(t in page.locator('#rainBody').inner_text() for t in ['13:00','10:00','16:00','Vườn hoa','Bảo tàng'])
    page.screenshot(path=out/'preview.png')
    page.locator('#rainClose').click()
    page.locator('#btnAiManualEdit').click()
    page.wait_for_url('**/edit_plan.html?*')
    page.locator('.manual-day-pill.active').wait_for()
    assert 'day=2' in page.url and 'Ngày 2' in page.locator('.manual-day-pill.active').inner_text()
    page.locator('#btnAddStop').click()
    page.locator('.btn-explore-quick-add').first.wait_for()
    assert len(writes)==0
    state['disconnect']=True
    page.locator('.btn-explore-quick-add').first.click()
    page.wait_for_url('**/edit_plan.html?*')
    page.get_by_text('Bliss Coffee',exact=False).first.wait_for()
    assert len(writes)==1
    page.reload()
    page.locator('#manualStopsList').get_by_text('Bliss Coffee',exact=False).first.wait_for()
    page.screenshot(path=out/'saved.png')
    state['disconnect']=False
    page.goto(start)
    page.locator('#btnAiPillGreen').click()
    page.locator('#rainBody button').first.click()
    page.wait_for_url('**/itinerary.html?*day=2*')
    page.locator('#itineraryTimelineContainer').get_by_text('Bảo tàng Lâm Đồng').first.wait_for()
    assert [x['place_id'] for x in trip['days'][1]['items']]==['indoor','cafe']
    assert len(writes)==2
    state['rain']=False
    page.goto(start)
    page.locator('#itineraryTimelineContainer').get_by_text('Bliss Coffee').first.wait_for()
    assert not page.locator('#aiReplanningBox').is_visible()
    assert not errors,errors
    print("OK: 3 rainy days, preview without write, manual day 2, lost response readback, reload, replacement and unavailable weather")
    browser.close()
with sync_playwright() as pw:scenario(pw)
