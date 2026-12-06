"""Deterministic cost engine. Decimal arithmetic; no external data or AI."""
from decimal import Decimal, InvalidOperation
D=Decimal
ZERO=D(0)
class CalcError(ValueError): pass

def n(v, label='Valor', positive=False):
    try:
        if v is None or v == '' or isinstance(v,bool): raise ValueError()
        x=D(str(v).replace(',','.'))
        if not x.is_finite() or x<0 or (positive and x<=0) or x> D('1e12'): raise ValueError()
        return x
    except (ValueError,InvalidOperation): raise CalcError(f'{label}: informe um número {"positivo" if positive else "não negativo"}.')
def get(a,k,default=0,positive=False): return n(a.get(k,default),k,positive)
def pct(a,k):
    x=get(a,k)/100
    if x>=1: raise CalcError(f'{k}: percentual deve ser inferior a 100%.')
    return x
def divide(a,b): return a/b if b else None
def price(cost,p,m=ZERO):
    if p+m>=1: raise CalcError('Tributos, comissões e margem devem somar menos de 100%.')
    return cost/(1-p-m)
def result(**kw): return kw

def legs(a):
    if a.get('trechos'):
        loaded=empty=other=ZERO
        for leg in a['trechos']:
            km=get(leg,'km'); typ=leg.get('tipo')
            if typ=='carregado': loaded+=km
            elif typ=='vazio': empty+=km
            elif typ=='adicional vazio': other+=km
            else: raise CalcError('Tipo de trecho inválido.')
    else: loaded=get(a,'carregado');empty=get(a,'vazio');other=get(a,'adicional')
    total=loaded+empty+other
    if total<=0: raise CalcError('A quilometragem total precisa ser positiva.')
    return loaded,empty,other,total

def quick(a):
    loaded, empty, additional, total = legs(a)
    rate = get(a, 'preco_km', positive=True)
    if a.get('pedagio_por_conta_do_contratante') is True:
        extras = get(a, 'extras')
    elif a.get('express') == 1:
        extras = get(a, 'extras')
        if not a.get('pedagio_incluso'):
            extras += get(a, 'pedagio')
    else:
        extras = ZERO if a.get('despesas_inclusas') else get(a, 'pedagio') + get(a, 'extras')
    base = total * rate
    gross = base + extras
    quote = result(km_total=total, km_carregado=loaded, km_vazio=empty + additional,
                   frete_base=base, adicionais=extras, frete_total=gross, receita_km=gross / total,
                   receita_km_carregado=divide(gross, loaded),
                   memoria=f'({loaded} + {empty} + {additional}) × {rate} + {extras}')
    weight = get(a, 'peso') if a.get('peso') else ZERO
    if weight:
        quote['preco_ton'] = gross / weight
    if a.get('express') == 1:
        if not weight:
            raise CalcError('Informe o peso em toneladas.')
        step = str(a.get('arredondar', '0.01'))
        if step not in ('0.01', '0.5', '1', '5'):
            raise CalcError('Arredondamento inválido.')
        increment = D(step)
        quote['comercial_ton'] = (gross / (weight * increment)).to_integral_value(rounding='ROUND_CEILING') * increment
    if weight and a.get('densidade'):
        volume = weight / get(a, 'densidade', positive=True)
        quote.update(preco_m3=divide(gross, volume), volume=volume)
    return quote

def depreciation(a):
    v=get(a,'valor');r=get(a,'residual');months=get(a,'meses',positive=True);km=get(a,'km_mensal',positive=True)
    if r>v: raise CalcError('Valor residual não pode superar valor atual.')
    monthly=(v-r)/months
    return result(depreciacao_mensal=monthly,custo_km=monthly/km,memoria=f'({v} − {r}) ÷ {months} ÷ {km}')
def tires(a):
    q=get(a,'quantidade',positive=True);p=get(a,'aquisicao');r=get(a,'recapagens');rc=get(a,'custo_recapagem');s=get(a,'residual');x=get(a,'extras');km=get(a,'vida_km',positive=True)
    total=q*(p+r*rc-s)+x
    if total<0: raise CalcError('Custo líquido negativo.')
    return result(custo_ciclo=total,custo_km=total/km,memoria=f'({q} × ({p} + {r} × {rc} − {s}) + {x}) ÷ {km}')
def conversion(a):
    if 'densidade' not in a:
        weight = get(a, 'peso', positive=True)
        volume = get(a, 'volume', positive=True)
        price_per_ton = get(a, 'preco_ton')
        return result(preco_m3=weight * price_per_ton / volume,
                      memoria=f'{weight} t × {price_per_ton} R$/t ÷ {volume} m³')
    d=get(a,'densidade',positive=True);w=get(a,'peso');v=get(a,'volume');p=get(a,'preco_ton')
    return result(volume_m3=w/d,peso_ton=v*d,preco_m3=p*d,memoria=f'Volume = peso ÷ {d}; peso = volume × {d}; preço/m³ = preço/t × {d}')
def material(a):
    w=get(a,'peso',positive=True);rows=[];total=ZERO
    for k in ('material','frete','margem','extras'):
        x=get(a,k);total+=x;rows.append(dict(item=k,preco_ton=x))
    return result(preco_ton=total,valor_total=w*total,composicao=rows,memoria=f'({" + ".join(str(x["preco_ton"]) for x in rows)}) × {w} t')
def volume(a):
    length=get(a,'comprimento',positive=True);width=get(a,'largura',positive=True);factor=D(100) if a.get('centimetros') else D(1)
    raw=a.get('profundidades',[])
    if isinstance(raw,str): raw=raw.split(';')
    depths=[n(x,'Profundidade')/factor for x in raw]
    if not depths: raise CalcError('Informe as profundidades.')
    length/=factor;width/=factor;avg=sum(depths)/len(depths);v=length*width*avg
    return result(profundidade_media=avg,volume_m3=v,valor_carga=v*get(a,'preco_m3'),memoria=f'{length} × {width} × {avg}; aproximação por seções de comprimento igual.')

def costs(a):
    km=get(a,'km_mensal',positive=True); diesel=get(a,'diesel');cl=get(a,'consumo_carregado',positive=True);ce=get(a,'consumo_vazio',positive=True);empty=pct(a,'vazio_pct');days=get(a,'dias',positive=True);trips=get(a,'viagens')
    f=diesel*((1-empty)/cl+empty/ce); rows=[dict(item='Diesel',grupo='variável',mensal=f*km,custo_km=f,caixa=True)]; percentages=ZERO; monthly_direct=ZERO; recurring=ZERO; cash=ZERO
    for r in a.get('custos',[]):
        name=str(r.get('nome','')).strip(); group=r.get('grupo','variável'); period=r.get('periodo'); val=get(r,'valor')
        if not name: raise CalcError('Identifique a despesa.')
        if name.casefold() in ('diesel','combustível','combustivel'): raise CalcError('Diesel já calculado separadamente.')
        if group not in ('fixo','variável','administrativo','financeiro'): raise CalcError('Grupo inválido.')
        if period=='percentual':
            percentages+=val/100;continue
        if period=='km': m=val*km
        elif period=='mensal':m=val
        elif period=='anual':m=val/12
        elif period=='diária':m=val*days;monthly_direct+=m
        elif period=='viagem':m=val*trips;monthly_direct+=m
        else: raise CalcError('Periodicidade inválida.')
        iscash=not bool(r.get('nao_caixa'))
        if iscash: cash+=m
        if period not in ('diária','viagem'): recurring+=m
        rows.append(dict(item=name,grupo=group,mensal=m,custo_km=m/km,caixa=iscash))
    p=percentages+pct(a,'tributos')+pct(a,'comissoes');target=pct(a,'margem');minm=pct(a,'margem_minima');total=f*km+recurring+monthly_direct
    for row in rows: row['participacao']=divide(row['mensal']*100,total)
    groups={g:sum((r['custo_km'] for r in rows if r['grupo']==g),ZERO) for g in ('fixo','variável','administrativo','financeiro')}
    return result(custo_mensal=total,custo_economico_km=total/km,custo_caixa_km=(f*km+cash)/km,custo_recorrente_sem_diesel_km=recurring/km,custo_especifico_previsto_mensal=monthly_direct,custo_fixo_km=groups['fixo'],custo_variavel_km=groups['variável'],custo_administrativo_km=groups['administrativo'],custo_financeiro_km=groups['financeiro'],percentual_receita=p*100,equilibrio_km=price(total/km,p),minimo_km=price(total/km,p,minm),ideal_km=price(total/km,p,target),meta_mensal=price(total,p,target),composicao=rows,memoria='Custos mensais ÷ km; preço = custo ÷ (1 − percentuais − margem). Custos por viagem/diária exigem valor específico na análise.')

def analysis(a):
    l,e,o,t=legs(a);d=get(a,'diesel');cl=get(a,'consumo_carregado',positive=True);ce=get(a,'consumo_vazio',positive=True);fixed=get(a,'custo_recorrente_km');w=get(a,'peso');off=get(a,'oferta');basis=a.get('base','viagem')
    units={'viagem':D(1),'tonelada':w,'km total':t,'km carregado':l}
    if basis == 'm³':
        if 'volume_medido' not in a and a.get('densidade'):
            units[basis] = w / get(a,'densidade',positive=True)  # Saved offers from the previous form.
        else:
            units[basis] = get(a,'volume_medido',positive=True)
    if basis not in units or units[basis]<=0: raise CalcError('Base da oferta ou quantidade inválida.')
    revenue=off*units[basis];fuel_l=l/cl+(e+o)/ce;fuel=fuel_l*d;extra=get(a,'pedagio')+get(a,'extras');base=fixed*t+fuel+extra;p=pct(a,'tributos')+pct(a,'comissoes')+pct(a,'outros_pct');m=pct(a,'margem');minm=pct(a,'margem_minima');ideal=price(base,p,m);tax=revenue*p;cost=base+tax;profit=revenue-cost;margin=divide(profit*100,revenue)
    status='prejuízo' if profit<0 else ('meta atingida' if margin is not None and margin>=m*100 else 'abaixo da meta')
    if not a.get('custos_confirmados'):status='informações insuficientes'
    return result(status=status,km_total=t,km_carregado=l,km_vazio=e+o,receita_bruta=revenue,litros=fuel_l,diesel_total=fuel,diesel_km=fuel/t,consumo_medio=divide(t,fuel_l),participacao_diesel=divide(fuel*100,cost),custos_base=base,tributos_comissoes=tax,custo_total=cost,lucro=profit,margem_real=margin,receita_km=revenue/t,custo_km=cost/t,lucro_km=profit/t,equilibrio=price(base,p),minimo_comercial=price(base,p,minm),preco_ideal=ideal,contraproposta_unidade=ideal/units[basis],memoria=f'{fixed} × {t} + ({l}/{cl} + {e+o}/{ce}) × {d} + {extra}; lucro = receita − custos − receita × {p}')
def outsource(a):
    rev=get(a,'receita',positive=True);pay=get(a,'repasse');x=get(a,'administrativo')+get(a,'documentacao')+get(a,'seguro')+get(a,'financeiro');p=pct(a,'tributos')+pct(a,'outros_pct');m=pct(a,'margem');price(ZERO,p,m);profit=rev*(1-p)-pay-x;trips=get(a,'viagens',positive=True);gap=max(ZERO,get(a,'prazo_receber')-get(a,'prazo_pagar'));working=(pay+x+rev*p)*trips/30*gap
    return result(lucro=profit,margem_real=profit/rev*100,repasse_maximo=rev*(1-p-m)-x,resultado_mensal=profit*trips,capital_giro_estimado=working,memoria='Receita × (1 − percentuais) − repasse − despesas. Giro: desembolso médio diário × dias de descasamento; hipótese de fluxo uniforme em 30 dias.')
def stopped(a):
    fixed=get(a,'fixos_mensais');hours=get(a,'horas_mes',positive=True);rate=fixed/hours;wait=get(a,'espera');free=get(a,'franquia')
    return result(custo_hora=rate,custo_4h=rate*4,custo_8h=rate*8,custo_12h=rate*12,custo_diaria=rate*get(a,'horas_diaria',positive=True),cobranca_economica=max(ZERO,wait-free)*rate,memoria=f'{fixed} ÷ {hours}; cobrança interna, não estadia legal.')
def target(a):
    km=get(a,'km_mensal',positive=True);days=get(a,'dias',positive=True);cost=get(a,'fixos')+get(a,'variavel_km')*km;p=pct(a,'tributos')+pct(a,'comissoes');m=pct(a,'margem');goal=price(cost,p,m);bill=km*(1-pct(a,'nao_faturado'))
    return result(equilibrio=price(cost,p),meta_mes=goal,meta_dia=goal/days,meta_semana=goal*12/52,meta_ano=goal*12,meta_km_total=goal/km,meta_km_faturado=goal/bill,memoria='(Fixos + variável/km × km mensal) ÷ (1 − percentuais − margem).')
def cycle(a):
    b=dict(a);b['oferta']=get(a,'frete_ida')+get(a,'frete_retorno');b['base']='viagem';r=analysis(b);r['aproveitamento']=r['km_carregado']/r['km_total']*100;return r

def scenario(a):
    orig=analysis(a);b=dict(a);b['diesel']=get(a,'novo_diesel');b['consumo_carregado']=get(a,'novo_consumo_carregado',positive=True);b['consumo_vazio']=get(a,'novo_consumo_vazio',positive=True);b['vazio']=get(a,'novo_vazio');b['custo_recorrente_km']=get(a,'novo_custo_km');b['oferta']=get(a,'nova_oferta');b['margem']=get(a,'nova_margem');b.pop('trechos',None);new=analysis(b)
    return result(atual=orig,simulado=new,diferenca_lucro=new['lucro']-orig['lucro'],memoria='Simulação independente; não altera cadastros.')
def compare(a):
    ops=a.get('operacoes',[])
    if not 1<=len(ops)<=5: raise CalcError('Informe de uma a cinco operações.')
    out=[]
    for op in ops:
        r=analysis(op);r['rota']=str(op.get('rota',''));r['horas']=get(op,'horas',positive=True);r['lucro_hora']=r['lucro']/r['horas'];out.append(r)
    out.sort(key=lambda x:x['lucro_hora'],reverse=True)
    return result(comparativo=out,memoria='Ordenação pelo lucro por hora de ocupação; só compare custos confirmados.')
ENGINES={'rapido':quick,'depreciacao':depreciation,'pneus':tires,'conversao':conversion,'material':material,'volume':volume,'custos':costs,'analise':analysis,'terceiros':outsource,'parado':stopped,'meta':target,'retorno':cycle,'cenarios':scenario,'comparador':compare}

def calculate(kind,data):
    if kind not in ENGINES: raise CalcError('Calculadora inválida.')
    return ENGINES[kind](data)
def serial(v):
    if isinstance(v,D): return str(v)
    if isinstance(v,dict):return {k:serial(x) for k,x in v.items()}
    if isinstance(v,list):return [serial(x) for x in v]
    return v
