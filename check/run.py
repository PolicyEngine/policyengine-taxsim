# runs the hosted app's own function on made-up records with the pinned packages, and writes one JSON file
import sys,json,importlib.util,platform,datetime
from importlib.metadata import distributions
from pathlib import Path
from unittest.mock import MagicMock
D=Path(__file__).parent; sys.modules['modal']=MagicMock()
s=importlib.util.spec_from_file_location('api_new',sys.argv[1]); api=importlib.util.module_from_spec(s); s.loader.exec_module(api)
base=dict(disable_salt=False,assume_w2_wages=False,scorp_treatment=None,idtl=2)
V={'records':('records.csv',{}),'marker':('marker.csv',{}),'options':('options.csv',{}),'options-disable-salt':('options.csv',dict(disable_salt=True)),'options-w2':('options.csv',dict(assume_w2_wages=True)),'options-active':('options.csv',dict(scorp_treatment='active')),'options-passive':('options.csv',dict(scorp_treatment='passive')),'options-idtl0':('options.csv',dict(idtl=0)),'options-idtl5':('options.csv',dict(idtl=5))}
out={'at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'platform':platform.platform(),'python':platform.python_version(),'packages':{d.metadata['Name']:d.version for d in distributions()},'answers':{}}
for k,(f,o) in V.items():
    try: out['answers'][k]=api._run_taxsim((D/f).read_text(),**{**base,**o})
    except Exception as e: out['answers'][k]={'error':f'{type(e).__name__}: {e}'}
    print(k,str(out['answers'][k])[:150].replace('\n',' | '),flush=True)
Path(sys.argv[2]).write_text(json.dumps(out))
