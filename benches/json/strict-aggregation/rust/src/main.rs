use serde::Deserialize;
use serde::de::{SeqAccess, Visitor, MapAccess, value::MapAccessDeserializer};
use std::fmt;

const OFFSET:u64=14695981039346656037;
const PRIME:u64=1099511628211;
fn mix(h:u64,v:u64)->u64{(h^v).wrapping_mul(PRIME)}
fn string_hash(bytes:&[u8])->u64{bytes.iter().fold(OFFSET,|h,&v|mix(h,u64::from(v)))}

struct StringDigest(u64);
impl<'de> Deserialize<'de> for StringDigest{
 fn deserialize<D:serde::Deserializer<'de>>(d:D)->Result<Self,D::Error>{
  struct V;
  impl<'de> Visitor<'de> for V{
   type Value=StringDigest;
   fn expecting(&self,f:&mut fmt::Formatter)->fmt::Result{f.write_str("valid Unicode string")}
   fn visit_str<E:serde::de::Error>(self,s:&str)->Result<Self::Value,E>{Ok(StringDigest(string_hash(s.as_bytes())))}
   fn visit_borrowed_str<E:serde::de::Error>(self,s:&'de str)->Result<Self::Value,E>{self.visit_str(s)}
  }
  d.deserialize_str(V)
 }
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Record{id:u64,service:StringDigest,error:bool,latency:u64}
struct ObjectRecord(Record);
impl<'de> Deserialize<'de> for ObjectRecord{
 fn deserialize<D:serde::Deserializer<'de>>(d:D)->Result<Self,D::Error>{
  struct V;
  impl<'de> Visitor<'de> for V{
   type Value=ObjectRecord;
   fn expecting(&self,f:&mut fmt::Formatter)->fmt::Result{f.write_str("record object")}
   fn visit_map<A:MapAccess<'de>>(self,map:A)->Result<Self::Value,A::Error>{
    Record::deserialize(MapAccessDeserializer::new(map)).map(ObjectRecord)
   }
  }
  d.deserialize_map(V)
 }
}
fn aggregate(data:&str)->Result<String,serde_json::Error>{
 struct Totals;
 impl<'de> Visitor<'de> for Totals{
  type Value=(u64,u64,u64,u64);
  fn expecting(&self,f:&mut fmt::Formatter)->fmt::Result{f.write_str("array of records")}
  fn visit_seq<A:SeqAccess<'de>>(self,mut a:A)->Result<Self::Value,A::Error>{
   let(mut rows,mut count,mut sum,mut digest)=(0u64,0u64,0u64,OFFSET);
   while let Some(ObjectRecord(row))=a.next_element::<ObjectRecord>()?{
    rows+=1;
    if row.error{count+=1;sum=sum.checked_add(row.latency).ok_or_else(||serde::de::Error::custom("sum overflow"))?;}
    digest=mix(mix(mix(mix(digest,row.id),row.service.0),u64::from(row.error)),row.latency);
   }
   Ok((rows,count,sum,digest))
  }
 }
 let mut de=serde_json::Deserializer::from_str(data);
 let(rows,count,sum,digest)=serde::Deserializer::deserialize_seq(&mut de,Totals)?;
 de.end()?;Ok(format!("{rows} {count} {sum} {digest}"))
}
fn main()->Result<(),Box<dyn std::error::Error>>{
 let args:Vec<_>=std::env::args().skip(1).collect();
 if args.len()!=1{return Err("expected one JSON file argument".into())}
 let data=std::fs::read_to_string(&args[0])?;
 println!("{}",aggregate(&data)?);Ok(())
}
#[test]fn empty(){assert_eq!(aggregate("[]").unwrap(),"0 0 0 14695981039346656037");}
