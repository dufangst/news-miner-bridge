apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: news-miner
  annotations:
    __INGRESS_ANNOTATIONS__
    nginx.ingress.kubernetes.io/proxy-body-size: "2m"
    nginx.ingress.kubernetes.io/proxy-read-timeout: "600"
    nginx.ingress.kubernetes.io/proxy-send-timeout: "600"
spec:
  ingressClassName: __INGRESS_CLASS__
  rules:
    - host: __INGRESS_HOST__
      http:
        paths:
          - path: __INGRESS_PATH__
            pathType: Prefix
            backend:
              service:
                name: bridge
                port:
                  number: 8088
__INGRESS_TLS__
