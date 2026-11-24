import math


def fraction(values):
    values=list(values)
    return {'correct':sum(values),'total':len(values),'rate':sum(values)/len(values) if values else None}


def latency(values):
    values=sorted(values)
    def quantile(p):
        if not values:return None
        position=(len(values)-1)*p;low=math.floor(position);high=math.ceil(position)
        return values[low]+(values[high]-values[low])*(position-low)
    return {'count':len(values),'mean_ms':sum(values)/len(values) if values else None,'p50_ms':quantile(.5),'p95_ms':quantile(.95),'method':'linear_interpolation'}


def summarize(rows,calls):
    evaluable=[r for r in rows if r['status'] in ('passed','failed')]
    def metric(field):return fraction(r[field] for r in evaluable if isinstance(r.get(field),bool))
    usages=[c['usage'] for c in calls if c.get('usage')]
    return {'intent_accuracy':fraction(r.get('intent_correct',False) for r in evaluable if r['stage'] in ('clarification','business_router')),
            'slot_accuracy':fraction(r.get('slots_correct',False) for r in evaluable if r['stage']=='clarification'),
            'reranker_accuracy':fraction(r['passed'] for r in evaluable if r['stage']=='reranker'),
            'tool_call_success':fraction(r['passed'] for r in evaluable if r['stage']=='tool_calling'),
            'json_compliance':fraction(c['json_valid'] for c in calls if isinstance(c.get('json_valid'),bool)),
            'planner_success':fraction(r['passed'] for r in evaluable if r['stage']=='workflow_planner'),
            'overall_task_success':{'automatically_evaluable':len(evaluable),'passed':sum(r['passed'] for r in evaluable),
                'rate_on_evaluable':sum(r['passed'] for r in evaluable)/len(evaluable) if evaluable else None,
                'manual_review':sum(r['status']=='manual_review' for r in rows),'total_cases':len(rows),'fully_graded_rate':None},
            'case_latency':latency(r['duration_ms'] for r in rows),'model_latency':latency(c['duration_ms'] for c in calls),
            'tokens':{'input':sum(u['input'] for u in usages) if usages else None,'output':sum(u['output'] for u in usages) if usages else None,
                      'calls_with_usage':len(usages),'calls_without_usage':len(calls)-len(usages)},
            'cost':None,'cost_reason':'no_verified_supplier_price_configured','model_calls':len(calls)}


def compare(reports):
    pairs=[]
    for i,left in enumerate(reports):
        for right in reports[i+1:]:
            a={r['id']:r for r in left['results']};b={r['id']:r for r in right['results']}
            for key in sorted(a.keys()&b.keys()):
                x,y=a[key],b[key]
                pairs.append({'case':key,'left':left['target']['name'],'right':right['target']['name'],
                    'fair_inputs':bool(x.get('input_hashes') and x.get('input_hashes')==y.get('input_hashes') and x.get('prompt_hashes')==y.get('prompt_hashes')),
                    'left_status':x['status'],'right_status':y['status']})
    return pairs
