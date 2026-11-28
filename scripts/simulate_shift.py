"""Paired finite-shift simulation. The bundled scenario is entirely synthetic."""
import argparse
import json
from pathlib import Path
from app.routing.scenario import Scenario,compare_shifts

ROOT=Path(__file__).resolve().parents[1]

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scenario',type=Path,default=ROOT/'examples'/'shift.json')
    parser.add_argument('--seeds',type=int,nargs='+',default=[42,43,44,45,46])
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    scenario=Scenario.model_validate_json(args.scenario.read_text())
    report=compare_shifts(scenario,args.seeds)
    if args.output:
        # Never overwrite existing results.
        with args.output.open('x',encoding='utf-8') as f:json.dump(report,f,ensure_ascii=False,indent=2)
    print(json.dumps({'synthetic':True,'seeds':report['seeds'],'paired_vs_fixed':report['paired_vs_fixed'],
                      'replicates':[{'seed':r['seed'],'results':[{
                        'policy':x['policy'],'arrived':x['arrived'],'no_shows':x['no_shows'],'completed':x['completed'],
                        'unfinished':x['unfinished'],'completed_visit_p90_seconds':x['completed_visit_p90_seconds'],
                        'elapsed_p90_lower_bound_seconds':x['elapsed_p90_lower_bound_seconds']
                       } for x in r['results']]} for r in report['replicates']],
                      'warning':report['warning']},ensure_ascii=False,indent=2))

if __name__=='__main__':main()
