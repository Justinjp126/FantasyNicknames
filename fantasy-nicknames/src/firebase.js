import { initializeApp } from "firebase/app";
import { getFirestore } from "firebase/firestore";

const firebaseConfig = {
  apiKey: "AIzaSyAxyPGcJPN8qHJ2paKQAauQT9sEqHszi5M",
  authDomain: "fantasy-nicknames.firebaseapp.com",
  projectId: "fantasy-nicknames",
  storageBucket: "fantasy-nicknames.firebasestorage.app",
  messagingSenderId: "9438906342",
  appId: "1:9438906342:web:f0dee29648b23569f7f827",
  measurementId: "G-3PRWYS1HZH",
};

const app = initializeApp(firebaseConfig);
export const db = getFirestore(app);
