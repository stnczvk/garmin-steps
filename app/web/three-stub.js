/* Zaślepka zamiast three.js (biuro 3D wyłączone): Agencja i Skaner nie ściągają już ~600 kB biblioteki.
   Każde wywołanie THREE.* zwraca tę samą pustą atrapę, więc stary kod sceny wykonuje się bez rysowania. */
window.THREE=(()=>{let P;const h={get:(t,k)=>k==='then'?undefined:k===Symbol.toPrimitive?()=>0:k===Symbol.iterator?function*(){}:k==='domElement'?document.createElement('canvas'):P,
 set:()=>true,apply:()=>P,construct:()=>P,has:()=>false};P=new Proxy(function(){},h);return P})();
