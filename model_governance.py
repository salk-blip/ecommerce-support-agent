"""同步、单进程模型资源保护。仅治理模型请求，不执行工具。"""
import logging
import math
import os
import random
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from dataclasses import dataclass
from functools import lru_cache
from openai import OpenAI, APITimeoutError, APIConnectionError, APIStatusError

logger=logging.getLogger('enterprise_support.model_governance')


@dataclass(frozen=True)
class Policy:
    enabled: bool = True
    max_concurrency: int = 16
    queue_wait: float = 0.1
    attempt_timeout: float = 30
    total_timeout: float = 60
    max_retries: int = 0
    backoff: float = 0.1
    circuit_enabled: bool = False
    failure_threshold: int = 5
    cooldown: float = 30
    half_open_probes: int = 1

    def __post_init__(self):
        bounds={'max_concurrency':(1,64),'queue_wait':(0,5),'attempt_timeout':(.001,120),
                'total_timeout':(.001,180),'max_retries':(0,3),'backoff':(0,5),
                'failure_threshold':(1,100),'cooldown':(.001,600),'half_open_probes':(1,8)}
        for key,(low,high) in bounds.items():
            value=getattr(self,key)
            if not math.isfinite(value) or not low<=value<=high:raise ValueError('模型治理配置超出允许范围')

    @classmethod
    def from_env(cls):
        values={}
        booleans={'enabled','circuit_enabled'}
        integers={'max_concurrency','max_retries','failure_threshold','half_open_probes'}
        for key,field in cls.__dataclass_fields__.items():
            name='MODEL_GOVERNANCE_ENABLED' if key=='enabled' else 'MODEL_'+key.upper()
            value=os.getenv(name,str(field.default))
            if key in booleans:
                if value.strip().lower() not in ('true','false','1','0','yes','no'):raise ValueError('模型治理布尔配置无效')
                values[key]=value.strip().lower() in ('true','1','yes')
            else:
                try:values[key]=int(value) if key in integers else float(value)
                except ValueError:raise ValueError('模型治理数值配置无效') from None
        if values['max_retries'] > 1:
            raise ValueError('MODEL_MAX_RETRIES 只能配置为 0 或 1')
        return cls(**values)


def transient(exc):
    return isinstance(exc,(APITimeoutError,APIConnectionError)) or isinstance(exc,APIStatusError) and (exc.status_code==429 or exc.status_code in (500,502,503,504))


def health_failure(exc):
    return transient(exc) and not (isinstance(exc,APIStatusError) and exc.status_code==429)


def retry_after(exc):
    if not isinstance(exc,APIStatusError) or exc.status_code!=429:return None
    try:
        raw=exc.response.headers.get('retry-after')
        milliseconds=raw is None and 'retry-after-ms' in exc.response.headers
        raw=exc.response.headers.get('retry-after-ms','') if milliseconds else raw or ''
        try:value=float(raw)/(1000 if milliseconds else 1)
        except ValueError:
            moment=parsedate_to_datetime(raw)
            if moment.tzinfo is None:moment=moment.replace(tzinfo=timezone.utc)
            value=max(0,(moment-datetime.now(timezone.utc)).total_seconds())
        return value if math.isfinite(value) and value>=0 else None
    except (ValueError,TypeError,OverflowError):return None


def sdk_attempt(create,kwargs,timeout):
    kwargs = dict(kwargs)
    on_delta = kwargs.pop('_stream_delta', None)
    if on_delta is not None:
        from llm.streaming import consume
        return consume(lambda: sdk_attempt(create, kwargs, timeout), on_delta, timeout)
    # with_options 复用原 HTTP 连接池，只禁用本次 SDK 重试，避免两层重试相乘。
    owner=getattr(create,'__self__',None)
    client=getattr(owner,'_client',None)
    if isinstance(client,OpenAI):
        return client.with_options(max_retries=0,timeout=timeout).chat.completions.create(**{**kwargs,'timeout':timeout})
    return create(**kwargs)  # 模拟/注入函数不扩展参数契约。


class Governor:
    def __init__(self,policy,clock=time.monotonic,sleep=time.sleep,jitter=lambda:random.uniform(0,.02)):
        self.policy=policy;self.clock=clock;self.sleep=sleep;self.jitter=jitter
        self.lock=threading.Lock();self.slots=threading.BoundedSemaphore(policy.max_concurrency)
        self.state='CLOSED';self.epoch=0;self.failures=0;self.opened=0;self.probes=0
        self.stats={'active':0,'max_active':0,'concurrency_rejections':0,'circuit_rejections':0,'attempts':0,'retries':0,'successes':0,'failures':0}

    def snapshot(self):
        with self.lock:return {**self.stats,'circuit_state':self.state}

    def admit_circuit(self):
        from errors import ServiceError
        with self.lock:
            if not self.policy.circuit_enabled:return self.epoch
            if self.state=='OPEN' and self.clock()-self.opened>=self.policy.cooldown:
                self.state='HALF_OPEN';self.probes=0
            if self.state=='OPEN' or self.state=='HALF_OPEN' and self.probes>=self.policy.half_open_probes:
                self.stats['circuit_rejections']+=1
                error=ServiceError('AI_CIRCUIT_OPEN','AI 服务暂时不可用，请稍后重试。',503)
                error.headers={'Retry-After':str(math.ceil(self.policy.cooldown))}
                raise error
            if self.state=='HALF_OPEN':self.probes+=1
            return self.epoch

    def finish_circuit(self,epoch,failed,*,succeeded=None):
        if succeeded is None:
            succeeded = not failed
        with self.lock:
            if not self.policy.circuit_enabled or epoch!=self.epoch:return
            if self.state=='HALF_OPEN':
                self.probes=max(0,self.probes-1)
                self.state='CLOSED' if succeeded else 'OPEN';self.opened=self.clock();self.failures=0;self.epoch+=1
            elif failed:
                self.failures+=1
                if self.failures>=self.policy.failure_threshold:
                    self.state='OPEN';self.opened=self.clock();self.epoch+=1
            else:self.failures=0

    def call(self,create,kwargs,operation):
        from errors import ServiceError, classify_error, request_id, model_attempt_details
        started=self.clock();deadline=started+self.policy.total_timeout
        if not self.slots.acquire(timeout=min(self.policy.queue_wait,self.policy.total_timeout)):
            with self.lock:
                self.stats['concurrency_rejections']+=1;rejections=self.stats['concurrency_rejections']
            logger.warning('model_admission request_id=%s operation=%s reason=capacity rejection_count=%d',request_id.get(),operation,rejections)
            category = 'AI_BUDGET_EXCEEDED' if self.clock() >= deadline else 'AI_CONCURRENCY_LIMITED'
            error=ServiceError('AI_CAPACITY_EXCEEDED','AI 服务繁忙，请稍后重试。',503,failure_category=category)
            error.headers={'Retry-After':'1'}
            error.circuit_breaker_state = self.state
            error.retry_count = 0
            raise error
        epoch=None;failed=False;attempt=0
        succeeded = False
        service_failure = None
        with self.lock:
            self.stats['active']+=1;self.stats['max_active']=max(self.stats['max_active'],self.stats['active'])
        try:
            epoch=self.admit_circuit()
            while True:
                remaining=deadline-self.clock()
                if remaining<=0:raise ServiceError('AI_SERVICE_TIMEOUT','AI 服务暂时无法响应，请稍后重试。',504,failure_category='AI_BUDGET_EXCEEDED')
                attempt+=1
                with self.lock:self.stats['attempts']+=1
                try:
                    response=sdk_attempt(create,kwargs,min(self.policy.attempt_timeout,remaining))
                    if self.clock()>=deadline:raise ServiceError('AI_SERVICE_TIMEOUT','AI 服务暂时无法响应，请稍后重试。',504,failure_category='AI_BUDGET_EXCEEDED')
                    with self.lock:self.stats['successes']+=1
                    succeeded = True
                    return response
                except (APITimeoutError,APIConnectionError,APIStatusError) as exc:
                    failed=health_failure(exc)
                    delay=retry_after(exc)
                    delay=delay if delay is not None else self.policy.backoff*(2**(attempt-1))+self.jitter()
                    retry='_stream_delta' not in kwargs and transient(exc) and attempt<=self.policy.max_retries and self.clock()+delay<deadline
                    logger.warning('model_attempt request_id=%s operation=%s attempt=%d retry=%s cause=%s status=%s delay_ms=%.2f circuit=%s',
                                   request_id.get(),operation,attempt,retry,type(exc).__name__,getattr(exc,'status_code',None),delay*1000,self.state)
                    if not retry:
                        error=classify_error(exc)
                        wait=retry_after(exc)
                        if wait is not None:error.headers={'Retry-After':str(math.ceil(wait))}
                        raise error from exc
                    with self.lock:self.stats['retries']+=1
                    self.sleep(delay)
                    failed=False  # 后续成功不算本次逻辑失败。
        except Exception as exc:
            with self.lock:self.stats['failures']+=1
            if isinstance(exc,ServiceError):
                service_failure = exc
                exc.retry_count=max(0,attempt-1)
                if exc.code=='AI_SERVICE_TIMEOUT':failed=True
            raise
        finally:
            if epoch is not None:self.finish_circuit(epoch,failed,succeeded=succeeded)
            if service_failure is not None:
                service_failure.circuit_breaker_state=self.state
            model_attempt_details.set((max(0,attempt-1), self.state, (self.clock()-started)*1000))
            with self.lock:self.stats['active']-=1
            self.slots.release()
            logger.info('model_governance request_id=%s operation=%s attempts=%d retries=%d circuit=%s duration_ms=%.2f',
                        request_id.get(),operation,attempt,max(0,attempt-1),self.state,(self.clock()-started)*1000)


@lru_cache(maxsize=8)
def _configured(policy):return Governor(policy)


def get_governor():return _configured(Policy.from_env())
