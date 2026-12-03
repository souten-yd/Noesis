"""QuickMT（ctranslate2）の常駐を段ごとに測る（段 1・測定の道具）。使い方: python qmt_mem_probe.py <モデルの置き場> <news.sqlite3 の写し>。読み込み・翻訳・unload_model・del+gc・malloc_trim の各段の RssAnon を出す。"""
import ctypes,gc,sys,time,json
def r():
    d={}
    for l in open('/proc/self/status'):
        if l.startswith(('RssAnon','RssFile')): d[l.split(':')[0]]=int(l.split()[1])//1024
    return d
import ctranslate2, sentencepiece as spm
P=sys.argv[1]   # 訳のモデルの置き場（読むだけ）
print('import',r())
tr=ctranslate2.Translator(P,device='cpu',compute_type='int8',intra_threads=2,inter_threads=1)
src=spm.SentencePieceProcessor(model_file=P+'/src.spm.model');tgt=spm.SentencePieceProcessor(model_file=P+'/tgt.spm.model')
print('loaded',r())
import sqlite3
t=[x[0] for x in sqlite3.connect(sys.argv[2]).execute("select title from news_items where title not glob '*[^ -~]*' limit 640")]
t0=time.time()
for i in range(0,len(t),32):
    toks=[src.encode(s,out_type=str) for s in t[i:i+32]]
    res=tr.translate_batch(toks,beam_size=2,max_batch_size=32,max_decoding_length=256)
    [tgt.decode(x.hypotheses[0]) for x in res]
print('translated 640 titles',round(time.time()-t0,1),'s',r())
tr.unload_model(); print('unload_model',r())
del tr; gc.collect(); print('del+gc',r())
ctypes.CDLL('libc.so.6').malloc_trim(0); print('malloc_trim',r())
