"""Fine-tune a local encoder on weak compliance labels; run with GPU."""
import argparse,json
from pathlib import Path
import numpy as np
from datasets import Dataset
from transformers import AutoTokenizer,AutoModelForSequenceClassification,Trainer,TrainingArguments,DataCollatorWithPadding
from .pipeline import LABELS,split,metrics

def main():
    p=argparse.ArgumentParser(); p.add_argument('--data',default='task3_output/compliance.jsonl'); p.add_argument('--out',default='task3_output/deberta'); p.add_argument('--model',default='microsoft/deberta-v3-small'); args=p.parse_args()
    rows=[json.loads(l) for l in Path(args.data).read_text(encoding='utf-8').splitlines()]; a,v,t=split(rows); tok=AutoTokenizer.from_pretrained(args.model, use_fast=False)
    def ds(ids):
        d=Dataset.from_list([{'text':rows[i]['text'],'context':rows[i]['context'],'labels':LABELS.index(rows[i]['label'])} for i in ids]); return d.map(lambda b:tok(b['text'],b['context'],truncation='longest_first',max_length=384),batched=True,remove_columns=['text','context'])
    model=AutoModelForSequenceClassification.from_pretrained(args.model,num_labels=len(LABELS),id2label=dict(enumerate(LABELS)),label2id={x:i for i,x in enumerate(LABELS)})
    trainer=Trainer(model=model,args=TrainingArguments(output_dir=args.out,num_train_epochs=3,per_device_train_batch_size=8,per_device_eval_batch_size=16,learning_rate=2e-5,report_to='none',seed=42),train_dataset=ds(a),data_collator=DataCollatorWithPadding(tok)); trainer.train(); trainer.save_model(args.out); tok.save_pretrained(args.out)
    def predict(ids):
        r=trainer.predict(ds(ids)); z=r.predictions; z=z-z.max(1,keepdims=True); e=np.exp(z); return 1-e[:,0]/e.sum(1),r.label_ids
    pv,yv=predict(v); threshold=float(np.quantile(pv[yv==0],.98,method='higher')); pt,yt=predict(t); result={'threshold':threshold,**metrics(yt!=0,pt>threshold)}; Path(args.out,'metrics.json').write_text(json.dumps(result,indent=2)); print(result)
if __name__=='__main__':main()
