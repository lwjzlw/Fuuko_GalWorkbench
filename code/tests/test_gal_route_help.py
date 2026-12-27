"""End to end local HTTP, CLI and sensitive-field checks on a blank synthetic game."""
from pathlib import Path
import tempfile, threading, unittest, sys, base64
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import gal_app, gal_service, gal_cli, gal_route_help as helper,gal_live

class LocalRoutes(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s=gal_service.Workbench(Path(tmp.name))
        gal_service.write_json(self.s.library_path,{'games':{'g':{'title':'雨'},'q':{}}},backup=False)
        self.serv=gal_app.make_server(self.s,0)
        th=threading.Thread(target=self.serv.serve_forever,kwargs={'poll_interval':.02},daemon=True)
        th.start()
        self.addCleanup(self.serv.server_close)
        self.addCleanup(th.join,2)
        self.addCleanup(self.serv.shutdown)
        r=patch.object(gal_cli,'_runtime',return_value={'url':'http://127.0.0.1:%s/'%self.serv.server_port})
        r.start()
        self.addCleanup(r.stop)

    def cli(self,a,**kw):
        return gal_cli.execute(dict(op='routes',action=a,game_id='g',**kw))

    def req(self,a,**kw):
        return self.s.route_request(dict(action=a,game_id='g',**kw))

    def test_basic(self):
        self.assertEqual(self.cli('status')['count'],0)
        self.assertFalse((self.s.data/'reading').exists())
        with self.assertRaises(gal_cli.ClientError):self.cli('undo',version=0)
        with self.assertRaises(gal_cli.ClientError):self.cli('choose',version=0,id=1,index=0)
        v=self.cli('add',version=0,title='雨宿り',kind='choice',options=['いく','やめる'],index=0,
                   note='do not display',confirmed=True)
        self.assertEqual(v['count'],1)
        self.assertNotIn('雨宿り',str(v))
        self.assertNotIn('do not display',str(self.cli('path')))
        self.assertEqual(self.cli('current')['path'][0]['index'],0)
        self.assertEqual(self.cli('choose',version=v['version'],id=1,index=1,confirmed=True)['current']['index'],1)
        with self.assertRaises(ValueError):self.req('moon_import',entries=[])
        with self.assertRaises(ValueError):self.req('moon_import',version=2)
        self.assertEqual(self.cli('status')['version'],2)

    def test_early_signal_and_revisions(self):
        f=gal_live.Follow(self.s.live,'g','play',gal_live.DEFAULT,True)
        self.s.live.active['g']=f
        f.propose(['川へ','山へ'],None,'ocr')
        self.assertEqual(self.s.live.status('g')['choice_hint']['label'],'待判断')
        code='@glink text=川へ target=*a\n@glink text=山へ target=*b\n@s\n*a\n@jump target=*c\n*b\n後日のお話\n@jump target=*c\n*c\n'
        files=[base64.b64encode(code.encode()).decode()]
        data=self.req('index',index_version=0,files=files)
        self.assertNotIn('後日のお話',str(data))
        self.assertEqual(self.s.live.status('g')['choice_hint']['label'],'短期变化')
        self.assertIsNone(helper.live_hint(self.s,'g','foreign',f.pending_key))
        with self.assertRaises(ValueError):self.req('index',index_version=0,files=files)
        self.assertEqual(self.req('map')['index_version'],1)
        got=self.req('add',title='小路',kind='choice',options=['川へ','山へ'],source_key=f.pending_key,
                     version=0,impact='route',evidence='player observation')
        self.assertEqual(got['nodes'][0]['assessment'],'conflict')
        self.assertIsNone(self.s.live.status('g')['choice_hint'])
        self.req('undo',version=1)
        self.assertIsNotNone(self.s.live.status('g')['choice_hint'])
        self.req('ignore',key=f.pending_key)
        self.assertIsNone(self.s.live.status('g')['choice_hint'])
        self.assertEqual(self.s.route_request(dict(game_id='q',action='map'))['index_version'],0)

if __name__=='__main__':unittest.main()
