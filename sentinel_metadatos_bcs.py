#!/usr/bin/env python3
"""Descarga los nueve catálogos INEGI y traduce códigos de series estatales BCS.
No descarga observaciones nacionales ni municipales. Los catálogos generales
son diccionarios necesarios para interpretar los datos.
"""
import argparse, csv, datetime as dt, hashlib, json, os, re, time
import unicodedata
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

BASE="https://www.inegi.org.mx/app/api/indicadores/desarrolladores/jsonxml"
CATS=[
 ("CL_GEO_AREA","03","Áreas geográficas: solo BCS"),
 ("CL_STATUS","null","Estatus de la información"),
 ("CL_SOURCE","null","Fuente"),
 ("CL_FREQ","null","Frecuencia"),
 ("CL_NOTE","null","Notas"),
 ("CL_INDICATOR","null","Indicadores"),
 ("CL_TOPIC","null","Tema"),
 ("CL_UNIT","null","Unidad de medida"),
 ("CL_UNIT_MULT","null","Unidad multiplicadora"),
]
def norm(s):
    return " ".join(unicodedata.normalize("NFKD",str(s)).encode("ascii","ignore").decode().lower().split())

def valid_catalog(obj, name):
    if not isinstance(obj,dict) or str(obj.get("id","")).upper()!=name or not isinstance(obj.get("CODE"),list) or not obj["CODE"]:
        return False
    if not all(isinstance(item,dict) and "value" in item and "Description" in item for item in obj["CODE"]):
        return False
    if name=="CL_GEO_AREA":
        return all(norm(item["Description"])=="baja california sur" for item in obj["CODE"])
    return True

def read_catalog(path,name):
    try:
        raw=path.read_bytes()
        obj=json.loads(raw)
        if valid_catalog(obj,name):return raw,obj
    except (OSError,ValueError,TypeError):pass
    return None,None

def fetch(name,key,token):
    url=f"{BASE}/{name}/{key}/es/BISE/2.0/{quote(token,safe='')}?type=json"
    try:
        req=Request(url,headers={"User-Agent":"SENTINEL-Investigacion/1.0","Accept":"application/json"})
        with urlopen(req,timeout=90) as r:raw=r.read(100*1024*1024+1)
        if len(raw)>100*1024*1024:return None,None,"RESPUESTA_DEMASIADO_GRANDE"
        if token.encode() in raw:return None,None,"CREDENCIAL_EN_RESPUESTA"
        obj=json.loads(raw)
        if not valid_catalog(obj,name):return None,None,"CATALOGO_NO_VALIDADO"
        return raw,obj,"DESCARGADO"
    except HTTPError as e:return None,None,f"HTTP_{e.code}"
    except (URLError,TimeoutError,OSError):return None,None,"ERROR_RED"
    except (ValueError,TypeError):return None,None,"JSON_INVALIDO"

def write_csv(path,header,rows):
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.writer(f);w.writerow(header);w.writerows(rows)

def write_bytes(path,raw):
    tmp=path.with_suffix(".tmp")
    tmp.write_bytes(raw);tmp.replace(path)

def get_catalogs(meta,token,local_only=False,refresh=False):
    root=meta/"catalogos"
    root.mkdir(parents=True,exist_ok=True)
    catalogs={};rows=[]
    for name,key,label in CATS:
        path=meta/"catalogo_indicadores.json" if name=="CL_INDICATOR" else root/(name+".json")
        raw,obj=read_catalog(path,name)
        state="REUTILIZADO" if obj else "PENDIENTE"
        if not local_only and (obj is None or refresh):
            new,newobj,msg=fetch(name,key,token)
            if newobj:
                write_bytes(path,new);raw,obj,state=new,newobj,msg
            elif obj:
                state="REUTILIZADO_TRAS_"+msg
            else:
                state=msg
            time.sleep(.5)
        if obj:
            catalogs[name]={str(x["value"]):str(x["Description"]) for x in obj["CODE"]}
            n=len(catalogs[name])
            digest=hashlib.sha256(raw).hexdigest()
        else:
            n=0;digest=""
        rows.append((name,label,key,state,n,str(path.relative_to(meta)) if obj else "",digest,dt.datetime.now(dt.timezone.utc).isoformat()))
        print(name,state,n)
    write_csv(meta/"estado_metadatos.csv",["catalogo","descripcion","clave_consultada","estado","registros","archivo","sha256","fecha_revision_utc"],rows)
    return catalogs

def label(catalogs,cat,value):
    if value is None or str(value).strip()=="":return ""
    mapping=catalogs.get(cat,{})
    out=[]
    for k in re.split(r"[,;]",str(value)):
        k=k.strip()
        if not k:continue
        out.append(mapping.get(k,"PENDIENTE:"+k))
    return " | ".join(out)

def bcs_state_series(obj,identifier):
    series=obj.get("Series") if isinstance(obj,dict) else None
    if not isinstance(series,list) or not series:return False
    for s in series:
        if str(s.get("INDICADOR"))!=identifier or not isinstance(s.get("OBSERVATIONS"),list) or not s["OBSERVATIONS"]:return False
        for o in s["OBSERVATIONS"]:
            if str(o.get("COBER_GEO","")).strip() not in {"03","3"}:return False
    return True

def enrich(lote,catalogs,desde,hasta):
    data=[];series_rows=[];errors=[]
    for file in sorted(lote.glob("*.json")):
        if not file.stem.isdigit():continue
        try: obj=json.loads(file.read_bytes())
        except (OSError,ValueError):
            errors.append((file.name,"JSON_INVALIDO"));continue
        if not bcs_state_series(obj,file.stem):
            errors.append((file.name,"COBERTURA_NO_VALIDADA"));continue
        for s in obj["Series"]:
            ident=str(s["INDICADOR"])
            title=label(catalogs,"CL_INDICATOR",ident)
            base=[ident,title,s.get("TOPIC"),label(catalogs,"CL_TOPIC",s.get("TOPIC")),s.get("FREQ"),label(catalogs,"CL_FREQ",s.get("FREQ")),s.get("UNIT"),label(catalogs,"CL_UNIT",s.get("UNIT")),s.get("UNIT_MULT"),label(catalogs,"CL_UNIT_MULT",s.get("UNIT_MULT")),s.get("SOURCE"),label(catalogs,"CL_SOURCE",s.get("SOURCE")),s.get("NOTE"),label(catalogs,"CL_NOTE",s.get("NOTE")),s.get("STATUS"),label(catalogs,"CL_STATUS",s.get("STATUS")),s.get("LASTUPDATE")]
            series_rows.append(base)
            for o in s["OBSERVATIONS"]:
                period=str(o.get("TIME_PERIOD",""));match=re.match(r"^(\d{4})(?:\D|$)",period)
                if not match or not desde<=int(match.group(1))<=hasta:continue
                data.append(base+["03","Baja California Sur",period,o.get("OBS_VALUE"),o.get("OBS_EXCEPTION"),o.get("OBS_STATUS"),label(catalogs,"CL_STATUS",o.get("OBS_STATUS")),o.get("OBS_SOURCE"),label(catalogs,"CL_SOURCE",o.get("OBS_SOURCE")),o.get("OBS_NOTE"),label(catalogs,"CL_NOTE",o.get("OBS_NOTE")),file.name])
    header=["id","indicador","tema_id","tema","frecuencia_id","frecuencia","unidad_id","unidad","multiplicador_id","multiplicador","fuente_serie_id","fuente_serie","nota_serie_id","nota_serie","estatus_serie_id","estatus_serie","ultima_actualizacion"]
    write_csv(lote/"diccionario_series_bcs.csv",header,series_rows)
    write_csv(lote/f"observaciones_enriquecidas_bcs_{desde}_{hasta}.csv",header+["geo","entidad","periodo","valor_original","excepcion","estatus_obs_id","estatus_obs","fuente_obs_id","fuente_obs","nota_obs_id","nota_obs","archivo_original"],data)
    write_csv(lote/"revision_enriquecimiento.csv",["archivo","estado"],errors)
    print(f"{lote.name}: {len(series_rows)} series, {len(data)} observaciones, {len(errors)} archivos rechazados")
    return len(data)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--meta",type=Path,default=Path.home()/"SENTINEL/INEGI/metadatos")
    p.add_argument("--solo-unir",action="store_true",help="No consulta internet; reutiliza catálogos")
    p.add_argument("--actualizar",action="store_true",help="Consultar catálogos nuevamente")
    p.add_argument("--desde",type=int,default=2009)
    p.add_argument("--hasta",type=int,default=2026)
    a=p.parse_args()
    if a.desde>a.hasta:p.error("Rango temporal incorrecto")
    if a.solo_unir and a.actualizar:p.error("Opciones incompatibles")
    a.meta.mkdir(parents=True,exist_ok=True)
    token=os.getenv("INEGI_TOKEN","").strip()
    if not a.solo_unir and not token:p.error("Configura INEGI_TOKEN antes de descargar")
    catalogs=get_catalogs(a.meta,token,a.solo_unir,a.actualizar)
    regex=re.compile(r"envipe|endireh|endutih|victimizacion|dinamica de las relaciones|violencia|procuracion de justicia|imparticion de justicia|seguridad publica|derechos humanos|penitenciari|disponibilidad y uso de tecnologias|defunciones|mortalidad|censos y conteos de poblacion|ingresos y gastos|ocupacion y empleo")
    sources=[(i,d) for i,d in catalogs.get("CL_SOURCE",{}).items() if regex.search(norm(d))]
    write_csv(a.meta/"fuentes_sentinel_inegi.csv",["fuente_id","descripcion"],sources)
    print("Fuentes candidatas:",len(sources),"(el catálogo no prueba que existan indicadores vinculados para BCS).")
    base=a.meta.parent/"series_solo_bcs"
    lots=sorted(p for p in base.iterdir() if p.is_dir()) if base.exists() else []
    for lote in lots:enrich(lote,catalogs,a.desde,a.hasta)
    if not lots:print("Todavía no hay lotes de series; después corre --solo-unir.")
    print(f"Catálogos disponibles: {len(catalogs)}/9. Los códigos sin traducción quedan como PENDIENTE.")
    return 0 if len(catalogs)==9 else 2

if __name__=="__main__":
    raise SystemExit(main())
